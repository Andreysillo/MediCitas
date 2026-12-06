"""Fase `validar`: la integridad del staging antes de tocar lo visible (contrato 2, sección 5).

El catálogo no impone restricciones, así que se comprueban aquí, sobre el warehouse COMO VA A QUEDAR: las particiones
publicadas que no cambian más las preparadas. Si algo falla, no se publica y los lotes quedan FALLIDO en etl_lote.
"""

from functools import reduce
from pathlib import Path

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from etl import control, hecho, rutas
from etl import esquemas as E
from etl.dimensiones import TABLAS, clave_sustituta
from etl.lotes import carpeta_lotes
from etl.transformar import METRICAS, staging_id

# Marca de que este staging pasó la validación. `publicar` no acepta uno sin ella; `transformar` la borra con el staging.
VALIDADO = "_VALIDADO"

OBLIGATORIOS = (
    "cita_id",
    "clinica_id",
    "clinica_key",
    "profesional_key",
    "servicio_key",
    "fecha_creacion_key",
    "fecha_atencion_key",
    "fecha_cierre_key",
    "estado",
    "inicio_programado",
    "creada_en",
    "anio_mes_atencion",
)


class StagingInvalido(Exception):
    """El staging no se puede publicar."""


def cargar(data_root: Path, lotes: list[str]) -> tuple[Path, dict]:
    """El staging de estos lotes y su resumen. Falla si no es exactamente el que preparó `transformar` para ellos."""
    staging = rutas.staging(data_root, staging_id(lotes))
    if not (staging / METRICAS).is_file():
        raise StagingInvalido(
            f"no hay un staging preparado para {', '.join(lotes)}: ejecutar `transformar`"
        )
    resumen = rutas.leer_json(staging / METRICAS)
    if resumen["lotes"] != lotes:
        raise StagingInvalido(f"el staging es de los lotes {resumen['lotes']}, no de {lotes}")
    return staging, resumen


def filas_de_lote(data_root: Path, resumen: dict, dag_run_id: str | None) -> list[dict]:
    """Lo que etl_lote registra de cada lote: su manifiesto más los conteos de `transformar`."""
    filas = []
    for lote, m in resumen["por_lote"].items():
        manifiesto = rutas.leer_json(carpeta_lotes(data_root) / lote / "_MANIFEST.json")
        filas.append(
            {
                "lote_id": lote,
                "tipo": manifiesto["tipo"],
                "ventana_desde": manifiesto["ventana"]["desde"],
                "corte": manifiesto["ventana"]["corte"],
                "registros_leidos": m["leidos"],
                "registros_validos": m["validos"],
                "registros_rechazados": m["rechazados"],
                "registros_aplicados": m["aplicados"],
                "dag_run_id": dag_run_id,
                "iniciado_en": resumen["iniciado_en"],
            }
        )
    return filas


def problemas(spark: SparkSession, data_root: Path, staging: Path, resumen: dict) -> dict[str, int]:
    """regla -> cuántas filas la incumplen. Vacío si el staging se puede publicar."""
    cita = hecho.CLAVE_CITA
    meses = [p["particion"].split("=", 1)[1] for p in resumen["particiones"]]
    publicado = hecho.publicado(spark, data_root)
    preparado = (
        spark.read.schema(E.FACT_CITA).parquet(str(staging / hecho.TABLA))
        if rutas.tiene_datos(staging / hecho.TABLA)
        else spark.createDataFrame([], E.FACT_CITA)
    )
    resultado = publicado.where(~F.col(hecho.COLUMNA).isin(*meses)).unionByName(preparado)

    def repetidos(df: DataFrame, *columnas: str) -> DataFrame:
        return df.groupBy(*columnas).count().where("count > 1")

    def sin_dimension(claves: DataFrame, dimension: DataFrame) -> DataFrame:
        """Claves del hecho que no existen en su dimensión. Una clave nula tampoco existe."""
        return claves.distinct().join(dimension, claves.columns, "left_anti")

    malas = {
        "unicidad: cita repetida en fact_cita": repetidos(resultado.select(*cita), *cita),
        "obligatorios: columna nula en fact_cita": preparado.where(
            reduce(lambda a, b: a | b, [F.col(c).isNull() for c in OBLIGATORIOS])
        ),
        "banderas: no hay exactamente una de estado": preparado.where(
            sum(F.coalesce(F.col(b), F.lit(0)) for b in hecho.BANDERAS.values()) != 1
        ),
        "conservación: cita publicada que desaparece": (
            publicado.where(F.col(hecho.COLUMNA).isin(*meses))
            .select(*cita)
            .join(resultado.select(*cita), cita, "left_anti")
        ),
    }
    for entidad, tabla in TABLAS.items():
        sk = clave_sustituta(entidad)
        dimension = spark.read.schema(E.DIM[entidad]).parquet(str(staging / tabla))
        malas[f"unicidad: {E.CLAVE[entidad]} repetido en {tabla}"] = repetidos(
            dimension, E.CLAVE[entidad]
        )
        malas[f"unicidad: {sk} repetido en {tabla}"] = repetidos(dimension, sk)
        malas[f"referencias: {sk} de fact_cita no existe en {tabla}"] = sin_dimension(
            resultado.select(sk), dimension.select(sk)
        )

    # dim_fecha solo está en el staging la primera vez.
    fechas = next(
        d
        for d in (staging / "dim_fecha", rutas.tabla(data_root, "dim_fecha"))
        if rutas.tiene_datos(d)
    )
    claves_fecha = resultado.select(
        F.explode(F.array("fecha_creacion_key", "fecha_atencion_key", "fecha_cierre_key")).alias(
            "fecha_key"
        )
    )
    malas["referencias: fecha de fact_cita no existe en dim_fecha"] = sin_dimension(
        claves_fecha, spark.read.schema(E.DIM_FECHA).parquet(str(fechas)).select("fecha_key")
    )

    # Todas las reglas en una sola consulta.
    todas = reduce(
        DataFrame.unionByName,
        [df.select(F.lit(regla).alias("regla")) for regla, df in malas.items()],
    )
    return {f.regla: f["count"] for f in todas.groupBy("regla").count().orderBy("regla").collect()}


def validar(
    spark: SparkSession, data_root: Path, lotes: list[str], dag_run_id: str | None = None
) -> dict:
    lotes = sorted(set(lotes))
    if not lotes:
        return {"estado": "OK", "lotes": []}
    staging, resumen = cargar(data_root, lotes)
    encontrados = problemas(spark, data_root, staging, resumen)
    if encontrados:
        control.registrar_lotes(
            spark, data_root, filas_de_lote(data_root, resumen, dag_run_id), control.FALLIDO
        )
        raise StagingInvalido(
            "el staging no pasó la validación y no se publica:\n"
            + "\n".join(f"  - {regla} ({n})" for regla, n in encontrados.items())
        )
    control.registrar_particiones(
        spark,
        data_root,
        staging.name,
        [p["particion"] for p in resumen["particiones"]],
        control.PREPARADA,
    )
    (staging / VALIDADO).touch()
    return {"estado": "OK", "lotes": lotes}
