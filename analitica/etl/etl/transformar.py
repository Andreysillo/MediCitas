"""Fase `transformar` del DAG (06-dag.md, sección 4): de los lotes crudos al staging.

    lotes listos ──► leer y verificar (lotes.py)
                 ──► validar y normalizar (calidad.py) ──► rechazos ──► etl_cuarentena nueva en el staging
                 ──► deduplicar por versión contra el warehouse (versiones.py) ──► cambios del hecho
                 ──► dimensiones completas con claves estables y miembros inferidos (dimensiones.py)
                 ──► solo las particiones afectadas de fact_cita, completas (hecho.py)
                 ──► métricas por lote y lista de particiones en el staging

Repetible desde cero (reintentos de Airflow): empieza borrando el staging de cualquier intento anterior. Nada de lo que
hace es visible: solo escribe en `_staging/`.
"""

import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from pyspark.sql import DataFrame, SparkSession

from etl import cuarentena, dimensiones, hecho, rutas
from etl import esquemas as E
from etl.calidad import Preparado, preparar
from etl.lotes import leer_lotes
from etl.versiones import cambios, clasificar, versiones_aplicadas

METRICAS = "metricas.json"

# E2-12 (docs/etapa2/13-optimizacion.md): interpretar el archivo de citas una sola vez y sacar de ahí las válidas y las
# rechazadas. En False reproduce la versión inicial, que lo interpretaba dos veces; solo el experimento lo cambia.
MATERIALIZAR_CITAS = True


@dataclass
class Transformacion:
    """Lo que deja la fase. Los DataFrame son perezosos (para inspeccionar en las pruebas): leerlos después de publicar
    los recalcula contra el hecho NUEVO. Lo que vale es lo escrito en el staging."""

    resumen: dict  # la línea JSON que imprime la fase; también queda en <staging>/metricas.json
    staging: Path | None
    preparado: Preparado | None
    clasificadas: DataFrame | None
    cambios: DataFrame | None  # esquemas.CAMBIO: lo que debe cambiar en fact_cita


def staging_id(lotes: list[str]) -> str:
    """El staging de una ejecución se nombra con su lote más reciente (contrato 2: `_staging/<lote_id>/`)."""
    return max(lotes)


def _metricas(
    lectura_leidos: dict[str, int], clasificadas: DataFrame, rechazos: DataFrame
) -> dict[str, dict]:
    """Conteos por lote. Leídos sale del manifiesto ya verificado; lo demás, de dos agregaciones de Spark."""
    por_lote = {
        lote: {
            "leidos": n,
            "validos": 0,
            "rechazados": 0,
            "rechazados_dimensiones": 0,
            "aplicados": 0,
            "repetidos": 0,
            "atrasados": 0,
        }
        for lote, n in lectura_leidos.items()
    }
    nombre = {E.APLICADA: "aplicados", E.REPETIDA: "repetidos", E.ATRASADA: "atrasados"}
    for fila in clasificadas.groupBy("lote_id", "clasificacion").count().collect():
        por_lote[fila.lote_id][nombre[fila.clasificacion]] += fila["count"]
        por_lote[fila.lote_id]["validos"] += fila["count"]
    for fila in rechazos.groupBy("lote_id", "entidad").count().collect():
        campo = "rechazados" if fila.entidad == "cita" else "rechazados_dimensiones"
        por_lote[fila.lote_id][campo] += fila["count"]

    # E2-5: ningún registro se descarta sin rastro. Si esto falla hay un error en el ETL, no en los datos.
    for lote, m in por_lote.items():
        if m["leidos"] != m["validos"] + m["rechazados"]:
            raise RuntimeError(
                f"{lote}: {m['leidos']} citas leídas, pero {m['validos']} válidas + "
                f"{m['rechazados']} rechazadas"
            )
    return por_lote


def transformar(spark: SparkSession, data_root: Path, lotes: list[str]) -> Transformacion:
    iniciado_en = datetime.now(timezone.utc).isoformat()
    lotes = sorted(set(lotes))
    if not lotes:
        # 06-dag.md: una lista vacía no es un error, solo no hay nada que hacer.
        resumen = {
            "estado": "OK",
            "lotes": [],
            "leidos": 0,
            "validos": 0,
            "rechazados": 0,
            "aplicados": 0,
            "repetidos": 0,
            "atrasados": 0,
            "particiones": [],
        }
        return Transformacion(resumen, None, None, None, None)

    if rutas.diario(data_root).exists():
        # Una publicación quedó a medias: su staging y su respaldo son los que permiten revertirla. La tarea
        # `recuperar` corre antes que esta en el DAG; si llegamos aquí con el diario, algo se saltó ese paso.
        raise RuntimeError(
            f"hay una publicación en curso ({rutas.diario(data_root)}): ejecutar `recuperar` primero"
        )

    # Sin publicación en curso, todo el staging es de intentos anteriores (de este u otro conjunto de lotes): se
    # descarta entero.
    shutil.rmtree(rutas.staging_raiz(data_root), ignore_errors=True)
    staging = rutas.staging(data_root, staging_id(lotes))
    staging.mkdir(parents=True)

    lectura = leer_lotes(spark, data_root, lotes)
    preparado = preparar(lectura, materializar=MATERIALIZAR_CITAS)
    # Se usan más de una vez (métricas y staging): se calculan una sola. Se liberan al terminar, también si algo falla:
    # en una sesión que sigue viva (las pruebas, un reintento) cada caché olvidado ocupa memoria del driver y hace más
    # lenta cada consulta siguiente, que Spark compara contra todos los planes en caché.
    rechazos = preparado.cuarentena.persist()
    clasificadas = clasificar(preparado.citas, versiones_aplicadas(spark, data_root)).persist()
    try:
        cuarentena.preparar(spark, data_root, rechazos, lotes, staging / cuarentena.TABLA)
        por_lote = _metricas(lectura.leidos(), clasificadas, rechazos)

        cambios_hecho = cambios(clasificadas)
        instantaneas = {
            "clinica": preparado.clinicas,
            "profesional": preparado.profesionales,
            "servicio": preparado.servicios,
        }
        por_dimension = dimensiones.preparar(spark, data_root, instantaneas, cambios_hecho, staging)
        # Después de las dimensiones: el hecho toma sus claves sustitutas de las del staging.
        particiones = hecho.preparar(spark, data_root, cambios_hecho, staging)
    finally:
        for df in [rechazos, clasificadas, *preparado.materializados]:
            df.unpersist()

    totales = {
        campo: sum(m[campo] for m in por_lote.values())
        for campo in (
            "leidos",
            "validos",
            "rechazados",
            "rechazados_dimensiones",
            "aplicados",
            "repetidos",
            "atrasados",
        )
    }
    resumen = {
        "estado": "OK",
        "lotes": lotes,
        **totales,
        "iniciado_en": iniciado_en,
        "staging": str(staging),
        "por_lote": por_lote,
        "dimensiones": por_dimension,
        "particiones": particiones,
    }
    rutas.escribir_json(staging / METRICAS, resumen)
    return Transformacion(resumen, staging, preparado, clasificadas, cambios_hecho)
