"""Fases `publicar` y `recuperar`: hacer visible un staging validado, todo o nada (05-publicacion-recuperacion.md).

Parquet no tiene transacciones entre carpetas, así que el orden lo da un diario en disco:

    diario PUBLICANDO ─► bloquear consultas ─► intercambiar carpetas ─► catálogo y Thrift Server ─► diario COMPLETADA
                         └──────────── una falla aquí se REVIERTE ────────────────────────────┘
    diario COMPLETADA ─► etl_lote y etl_publicacion ─► habilitar consultas ─► limpiar ─► borrar el diario
                         └──────────── una falla aquí se TERMINA ─────────────────────────────┘

El punto sin retorno es un solo `rename`: el del diario con fase COMPLETADA. Cada paso, hacia atrás o hacia adelante, se
puede repetir, así que una falla durante la propia recuperación se resuelve volviendo a ejecutarla.

Revertir mueve lo nuevo de vuelta al staging, no lo borra: por eso un reintento de `publicar` (Airflow) puede revertir y
publicar otra vez sin repetir `transformar`.
"""

import os
import shutil
from pathlib import Path

from pyspark.sql import SparkSession

from etl import control, hecho, rutas
from etl.catalogo import Catalogo, SinCatalogo
from etl.validacion import VALIDADO, StagingInvalido, cargar, filas_de_lote

PUBLICANDO, COMPLETADA = "PUBLICANDO", "COMPLETADA"
TABLAS_DE_CONTROL = ["etl_lote", "etl_publicacion", "etl_ultima_carga"]


def _ruta(base: Path, entrada: dict) -> Path:
    return base / entrada["tabla"] / (entrada["particion"] or "")


def _entradas(data_root: Path, staging: Path, resumen: dict) -> list[dict]:
    """Qué se intercambia: las particiones afectadas del hecho y cada tabla que se preparó completa."""
    entradas = [
        {"tabla": hecho.TABLA, "particion": p["particion"], "vacia": p["filas"] == 0}
        for p in resumen["particiones"]
    ]
    entradas += [
        {"tabla": carpeta.name, "particion": None, "vacia": False}
        for carpeta in sorted(staging.iterdir())
        if carpeta.is_dir() and carpeta.name != hecho.TABLA
    ]
    return [{**e, "nueva": not _ruta(rutas.warehouse(data_root), e).exists()} for e in entradas]


def _tablas(diario: dict) -> list[str]:
    return sorted({e["tabla"] for e in diario["particiones"]})


def _rutas_de(data_root: Path, diario: dict, entrada: dict) -> tuple[Path, Path, Path]:
    return (
        _ruta(rutas.warehouse(data_root), entrada),
        _ruta(rutas.staging(data_root, diario["lote_id"]), entrada),
        _ruta(rutas.respaldo_raiz(data_root) / diario["lote_id"], entrada),
    )


def _mover(origen: Path, destino: Path) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    os.rename(origen, destino)


def _intercambiar(data_root: Path, diario: dict) -> None:
    # Solo para las pruebas (CA4): falla justo después de mover la entrada n, como si el proceso muriera ahí.
    fallar_tras = int(os.getenv("FALLAR_TRAS_ENTRADA", "0"))
    for n, entrada in enumerate(diario["particiones"], start=1):
        visible, preparada, respaldo = _rutas_de(data_root, diario, entrada)
        if visible.exists():
            _mover(visible, respaldo)
        if not entrada["vacia"]:
            _mover(preparada, visible)
        if n == fallar_tras:
            raise RuntimeError(f"falla simulada tras la entrada {n} (FALLAR_TRAS_ENTRADA)")


def _revertir(
    spark: SparkSession, data_root: Path, catalogo: Catalogo | SinCatalogo, diario: dict
) -> dict:
    for entrada in reversed(diario["particiones"]):
        visible, preparada, respaldo = _rutas_de(data_root, diario, entrada)
        # Lo visible es lo nuevo solo si ya salió del staging y, además, dejó respaldo o no había nada antes.
        if visible.exists() and not preparada.exists() and (respaldo.exists() or entrada["nueva"]):
            _mover(visible, preparada)
        if respaldo.exists():
            _mover(respaldo, visible)

    catalogo.sincronizar_particiones()
    catalogo.refrescar(_tablas(diario))
    control.registrar_particiones(
        spark, data_root, diario["lote_id"], _particiones(diario), control.REVERTIDA
    )
    control.registrar_lotes(spark, data_root, diario["lotes_aplicados"], control.PENDIENTE)
    control.estado_capa(
        spark, data_root, control.DISPONIBLE, control.ultima_carga(spark, data_root)
    )
    catalogo.refrescar(TABLAS_DE_CONTROL)
    shutil.rmtree(rutas.respaldo_raiz(data_root), ignore_errors=True)
    rutas.diario(data_root).unlink()
    return {"estado": "OK", "accion": "REVERTIDA", "lotes": diario["lotes"]}


def _completar(
    spark: SparkSession, data_root: Path, catalogo: Catalogo | SinCatalogo, diario: dict
) -> dict:
    control.registrar_lotes(spark, data_root, diario["lotes_aplicados"], control.APLICADO)
    control.registrar_particiones(
        spark, data_root, diario["lote_id"], _particiones(diario), control.PUBLICADA
    )
    # Reprocesar un lote viejo no hace retroceder el "último lote" que muestra el dashboard.
    anterior = control.ultima_carga(spark, data_root) or {"ultimo_lote_id": diario["lote_id"]}
    control.estado_capa(
        spark,
        data_root,
        control.DISPONIBLE,
        {
            "ultimo_lote_id": max(anterior["ultimo_lote_id"], diario["lote_id"]),
            "completada_en": diario["completada_en"],
        },
    )
    catalogo.refrescar(TABLAS_DE_CONTROL)
    shutil.rmtree(rutas.respaldo_raiz(data_root), ignore_errors=True)
    shutil.rmtree(rutas.staging(data_root, diario["lote_id"]), ignore_errors=True)
    rutas.diario(data_root).unlink()
    return {
        "estado": "OK",
        "accion": "COMPLETADA",
        "lotes": diario["lotes"],
        "aplicados": sum(f["registros_aplicados"] for f in diario["lotes_aplicados"]),
        "particiones": _particiones(diario),
    }


def _particiones(diario: dict) -> list[str]:
    return [e["particion"] for e in diario["particiones"] if e["particion"]]


def recuperar(spark: SparkSession, data_root: Path, catalogo: Catalogo | SinCatalogo) -> dict:
    """Deja el warehouse en un estado completo: el anterior si la publicación no terminó, el nuevo si ya había terminado."""
    if not rutas.diario(data_root).exists():
        return {"estado": "OK", "accion": "NADA"}
    diario = rutas.leer_json(rutas.diario(data_root))
    resolver = _completar if diario["fase"] == COMPLETADA else _revertir
    return resolver(spark, data_root, catalogo, diario)


def publicar(
    spark: SparkSession,
    data_root: Path,
    lotes: list[str],
    catalogo: Catalogo | SinCatalogo,
    dag_run_id: str | None = None,
) -> dict:
    lotes = sorted(set(lotes))
    if not lotes:
        return {"estado": "OK", "lotes": [], "aplicados": 0, "particiones": []}

    # Un diario aquí es de un intento anterior de esta misma tarea (Airflow la reintenta sin pasar por `recuperar`).
    previo = recuperar(spark, data_root, catalogo)
    if previo["accion"] == "COMPLETADA" and previo["lotes"] == lotes:
        return previo

    staging, resumen = cargar(data_root, lotes)
    if not (staging / VALIDADO).exists():
        raise StagingInvalido(f"el staging {staging.name} no está validado: ejecutar `validar`")

    # Sin diario, un respaldo es basura de una limpieza interrumpida.
    shutil.rmtree(rutas.respaldo_raiz(data_root), ignore_errors=True)
    catalogo.crear_tablas()
    diario = {
        "lote_id": staging.name,
        "lotes": lotes,
        "fase": PUBLICANDO,
        "particiones": _entradas(data_root, staging, resumen),
        "lotes_aplicados": filas_de_lote(data_root, resumen, dag_run_id),
    }
    rutas.escribir_json(rutas.diario(data_root), diario)

    control.estado_capa(
        spark, data_root, control.PUBLICANDO, control.ultima_carga(spark, data_root)
    )
    catalogo.refrescar(["etl_ultima_carga"])
    _intercambiar(data_root, diario)
    catalogo.sincronizar_particiones()
    catalogo.refrescar(_tablas(diario))

    diario |= {"fase": COMPLETADA, "completada_en": control.ahora()}
    rutas.escribir_json(rutas.diario(data_root), diario)
    return _completar(spark, data_root, catalogo, diario)
