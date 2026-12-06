"""Extracción por lotes del OLTP de MediCitas (Etapa 2: E2-1, E2-2, E2-3, E2-4).

Uso:  python -m extraccion          (DATABASE_URL con el rol app_extractor; DATA_ROOT, por defecto /data)

Cada ejecución produce UN lote crudo con las citas nuevas o modificadas desde el último lote, más la instantánea
completa de clínicas, profesionales y servicios. El formato es el del contrato 1
(docs/etapa2/01-contrato-lote-crudo.md) y la elección de las citas la explica docs/etapa2/02-estrategia-corte.md.

Orden de una ejecución, y por qué ninguna falla pierde cambios:
  1. Borrar _tmp/: lo que haya ahí es un intento anterior interrumpido, nunca un lote.
  2. Leer el punto de control: el corte del último lote listo (sin él, es la carga inicial).
  3. Pausar las escrituras de `cita`, tomar el corte, leer y soltar la pausa (una transacción corta).
  4. Escribir los archivos y el manifiesto en _tmp/<lote_id>/, y validarlos releyéndolos del disco.
  5. Renombrar _tmp/<lote_id>/ a lotes/<lote_id>/: aparece completo o no aparece.
  6. Recién entonces, mover el punto de control.
Si algo falla antes del paso 6, el punto de control no se movió y el siguiente intento repite la misma ventana: se
admiten relecturas (el ETL deduplica por versión), nunca pérdidas.

No es una tarea de Airflow: es un programa que el DAG llama. Al terminar imprime una línea JSON con los conteos y
tiempos de la ejecución, que el DAG registra (E2-6). No valida ni corrige los datos: eso es trabajo del ETL.
"""

import hashlib
import json
import os
import shutil
import sys
import time
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg import IsolationLevel
from psycopg.rows import dict_row

ESQUEMA_VERSION = 1

# Lo que contiene cada archivo, en el orden del contrato 1. Las columnas son exactamente las del contrato: el rol
# app_extractor no puede leer nada más (migración 012), así que aquí no puede colarse un dato de paciente (E2-10).
# Las citas van primero y las dimensiones después: toda dimensión que una cita del lote referencia ya estaba confirmada
# cuando se confirmó la cita, y con READ COMMITTED la consulta posterior la ve (02-estrategia-corte.md, sección 3).
CONSULTAS = {
    "citas.jsonl": """
        SELECT id AS cita_id, clinica_id, profesional_id, servicio_id, estado, inicio, fin, creada_en,
               cancelada_en, actualizada_en, cita_origen_id, version
          FROM cita
         -- desde inclusivo: una cita con la marca exacta del corte anterior se relee en vez de perderse.
         WHERE (%(desde)s::timestamptz IS NULL OR actualizada_en >= %(desde)s::timestamptz)
           AND actualizada_en <= %(corte)s
         ORDER BY actualizada_en, id""",
    "clinicas.jsonl": """
        SELECT id AS clinica_id, nombre, identificador, zona_horaria
          FROM clinica ORDER BY id""",
    "profesionales.jsonl": """
        SELECT p.id AS profesional_id, p.clinica_id, u.nombre, e.nombre AS especialidad, p.activo
          FROM profesional p
          JOIN usuario u      ON u.id = p.usuario_id
          JOIN especialidad e ON e.id = p.especialidad_id
         ORDER BY p.id""",
    "servicios.jsonl": """
        SELECT s.id AS servicio_id, s.clinica_id, s.nombre, e.nombre AS especialidad, s.duracion_minutos, s.activo
          FROM servicio s
          JOIN especialidad e ON e.id = s.especialidad_id
         ORDER BY s.id""",
}


class FallaInyectada(RuntimeError):
    """La provoca FALLAR_EXTRACCION_EN en las pruebas (CA4), para morir en un punto exacto y reproducible."""


def _fallar_si(paso: str) -> None:
    if os.getenv("FALLAR_EXTRACCION_EN") == paso:
        raise FallaInyectada(f"falla inyectada en el paso '{paso}'")


def _iso(instante: datetime) -> str:
    """UTC con Z y microsegundos (contrato 1): 2026-12-01T15:30:00.123456Z."""
    return instante.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _a_json(valor):
    """Lo que json no sabe serializar: instantes (a UTC) y uuid (a texto en minúscula)."""
    if isinstance(valor, datetime):
        return _iso(valor)
    return str(valor)


def _rutas(data_root: Path) -> dict[str, Path]:
    return {
        "tmp": data_root / "crudo" / "_tmp",
        "lotes": data_root / "crudo" / "lotes",
        "checkpoint": data_root / "control" / "extraccion_checkpoint.json",
    }


def _fsync_carpeta(carpeta: Path) -> None:
    """Un rename queda en la carpeta, no en el archivo: sin esto, un apagón justo después podría deshacerlo."""
    fd = os.open(carpeta, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _escribir_durable(ruta: Path, contenido: bytes) -> None:
    with open(ruta, "wb") as f:
        f.write(contenido)
        f.flush()
        os.fsync(f.fileno())


def _leer_checkpoint(ruta: Path) -> dict | None:
    if not ruta.exists():
        return None
    return json.loads(ruta.read_text(encoding="utf-8"))


def _guardar_checkpoint(ruta: Path, lote_id: str, corte: str) -> None:
    """Temporal y rename: el punto de control nunca queda a medias, o es el anterior o es el nuevo."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    temporal = ruta.with_suffix(".tmp")
    _escribir_durable(
        temporal, json.dumps({"ultimo_lote_id": lote_id, "ultimo_corte": corte}).encode("utf-8")
    )
    os.replace(temporal, ruta)
    _fsync_carpeta(ruta.parent)


def _leer_del_oltp(dsn: str, desde: str | None) -> tuple[datetime, dict[str, list[dict]], float]:
    """Pausa las escrituras de `cita`, toma el corte y lee todo en UNA transacción corta. Devuelve el corte, las filas
    de cada archivo y cuántos milisegundos duró la pausa (para medir si el OLTP la nota)."""
    with psycopg.connect(dsn, row_factory=dict_row) as con:
        # READ COMMITTED explícito, no el que traiga el servidor: con REPEATABLE READ la instantánea se tomaría en la
        # sentencia que espera la pausa y dejaría fuera justo las transacciones por las que esperó.
        con.isolation_level = IsolationLevel.READ_COMMITTED
        inicio_pausa = time.perf_counter()
        # La pausa dura hasta el COMMIT con que termina este `with`. Si una transacción larga la demora más que el
        # lock_timeout del rol (2 s), esto falla con LockNotAvailable antes de leer nada.
        corte = con.execute("SELECT extraccion_tomar_corte() AS corte").fetchone()["corte"]
        filas = {
            archivo: con.execute(sql, {"desde": desde, "corte": corte}).fetchall()
            for archivo, sql in CONSULTAS.items()
        }
    return corte, filas, (time.perf_counter() - inicio_pausa) * 1000


def _escribir_jsonl(ruta: Path, filas: Iterable[dict]) -> dict:
    """Escribe una línea por fila y devuelve el resumen del manifiesto: nombre, registros y SHA-256. `filas` puede ser
    un generador: se escribe a medida que llega, sin tener el lote entero en memoria (el generador de rendimiento).
    """
    sha = hashlib.sha256()
    registros = 0
    with open(ruta, "wb") as f:
        for fila in filas:
            linea = (json.dumps(fila, ensure_ascii=False, default=_a_json) + "\n").encode("utf-8")
            f.write(linea)
            sha.update(linea)
            registros += 1
        f.flush()
        os.fsync(f.fileno())
    return {"nombre": ruta.name, "registros": registros, "sha256": sha.hexdigest()}


def _contar_y_resumir(ruta: Path) -> tuple[int, str]:
    """Líneas y SHA-256 de un archivo, leyéndolo por pedazos de 1 MB: un archivo de cientos de MB no ocupa esa RAM."""
    sha = hashlib.sha256()
    registros = 0
    with open(ruta, "rb") as f:
        for pedazo in iter(lambda: f.read(1 << 20), b""):
            sha.update(pedazo)
            registros += pedazo.count(b"\n")
    return registros, sha.hexdigest()


def _validar(carpeta: Path, manifiesto: dict) -> None:
    """Relee cada archivo DEL DISCO y lo compara con el manifiesto: se valida lo que quedó escrito, no lo que había en
    memoria. Es la misma regla que aplica el ETL para aceptar un lote (contrato 1, sección 4)."""
    for archivo in manifiesto["archivos"]:
        registros, sha = _contar_y_resumir(carpeta / archivo["nombre"])
        if registros != archivo["registros"] or sha != archivo["sha256"]:
            raise RuntimeError(
                f"{archivo['nombre']} no coincide con el manifiesto: "
                f"{registros} registros y sha {sha[:12]} en el disco"
            )


def preparar_zona(data_root: Path) -> dict[str, Path]:
    """Deja _tmp/ vacío y lotes/ creado. Lo que haya en _tmp/ es un intento interrumpido: nunca se lee, se descarta."""
    rutas = _rutas(data_root)
    shutil.rmtree(rutas["tmp"], ignore_errors=True)
    rutas["tmp"].mkdir(parents=True)
    rutas["lotes"].mkdir(parents=True, exist_ok=True)
    return rutas


def escribir_lote(
    data_root: Path,
    corte: datetime,
    desde: str | None,
    filas: dict[str, Iterable[dict]],
    extraido_en: datetime | None = None,
) -> dict:
    """Escribe un lote completo con el protocolo del contrato 1 (sección 4) y devuelve su manifiesto: los cuatro
    archivos y el manifiesto en _tmp/, validación releyendo del disco, y un rename a lotes/ que lo hace aparecer de una
    vez. No mueve ningún punto de control: eso le toca a quien llama, y solo después de esto.

    La usan el extractor y el generador de rendimiento, así que un lote sintético y uno real tienen la misma forma y
    pasan por la misma validación: son intercambiables para el ETL por construcción, no por disciplina.
    """
    rutas = _rutas(data_root)
    lote_id = "L" + corte.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    final = rutas["lotes"] / lote_id
    if final.exists():
        # Dos cortes en el mismo segundo. No se pisa un lote listo: el siguiente intento tendrá otro corte.
        raise RuntimeError(f"el lote {lote_id} ya existe; reintentar en otro segundo")

    carpeta = rutas["tmp"] / lote_id
    carpeta.mkdir()
    archivos = [_escribir_jsonl(carpeta / nombre, filas[nombre]) for nombre in CONSULTAS]
    _fallar_si("archivos")
    manifiesto = {
        "lote_id": lote_id,
        "esquema_version": ESQUEMA_VERSION,
        "tipo": "INCREMENTAL" if desde else "INICIAL",
        "ventana": {"desde": desde, "corte": _iso(corte)},
        "extraido_en": _iso(extraido_en or datetime.now(timezone.utc)),
        "archivos": archivos,
        "estado": "LISTO",
    }
    _escribir_durable(
        carpeta / "_MANIFEST.json",
        (json.dumps(manifiesto, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    )
    _validar(carpeta, manifiesto)

    # El lote aparece completo en lotes/, de una vez.
    os.rename(carpeta, final)
    _fsync_carpeta(rutas["lotes"])
    return manifiesto


def extraer(dsn: str, data_root: Path) -> dict:
    """Produce un lote y devuelve el resumen de la ejecución."""
    empezo = time.perf_counter()

    # 1. Lo que haya en _tmp/ es un intento interrumpido: nunca se lee, se descarta.
    rutas = preparar_zona(data_root)

    # 2. Desde dónde: el corte del último lote listo. Sin punto de control, carga inicial.
    checkpoint = _leer_checkpoint(rutas["checkpoint"])
    desde = checkpoint["ultimo_corte"] if checkpoint else None

    # 3. La única parte que toca el OLTP, con la pausa tomada.
    corte, filas, pausa_ms = _leer_del_oltp(dsn, desde)

    # 4 y 5. Archivos y manifiesto en _tmp/, validación releyendo del disco y rename a lotes/.
    manifiesto = escribir_lote(data_root, corte, desde, filas)
    _fallar_si("renombrado")

    # 6. Solo con el lote ya listo y validado se mueve el punto de control (E2-2).
    corte_iso = manifiesto["ventana"]["corte"]
    _guardar_checkpoint(rutas["checkpoint"], manifiesto["lote_id"], corte_iso)

    return {
        "lote_id": manifiesto["lote_id"],
        "tipo": manifiesto["tipo"],
        "desde": desde,
        "corte": corte_iso,
        "registros": {a["nombre"]: a["registros"] for a in manifiesto["archivos"]},
        "pausa_ms": round(pausa_ms, 1),
        "duracion_ms": round((time.perf_counter() - empezo) * 1000, 1),
    }


def main() -> int:
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        print("falta DATABASE_URL (la conexión del rol app_extractor)", file=sys.stderr)
        return 2
    try:
        resumen = extraer(dsn, Path(os.getenv("DATA_ROOT", "/data")))
    except psycopg.errors.LockNotAvailable:
        # La pausa no llegó en 2 s (lock_timeout del rol): no se escribió nada y el punto de control no se movió.
        print(json.dumps({"estado": "FALLIDO", "motivo": "pausa_no_disponible"}), file=sys.stderr)
        return 1
    # Una línea JSON en stdout: el DAG la registra como métricas de la ejecución (E2-6).
    print(json.dumps({"estado": "LISTO", **resumen}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
