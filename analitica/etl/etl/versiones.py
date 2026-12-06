"""Deduplicación por versión, dentro de una ejecución y ENTRE ejecuciones (E2-5, E2-8).

Una cita se identifica por (clinica_id, cita_id) y su `version` sube en cada cambio confirmado del OLTP (migración 012).
De todas las copias de una cita, solo puede cambiar el hecho la de versión más alta, y solo si es MAYOR que la
`version_aplicada` que el hecho ya tiene. Comparar contra el warehouse, y no solo dentro del DataFrame, es lo que hace
que la deduplicación funcione entre ejecuciones:

- un lote repetido llega con las mismas versiones que ya están aplicadas: nada cambia (CA3);
- una relectura del corte (C01 y C02 del conjunto de control) llega con la misma versión: nada cambia;
- una versión atrasada (A05 v1 en el lote 3) es menor que la aplicada: no revierte el estado (CA5).

Cada cita válida queda clasificada (esquemas.APLICADA, REPETIDA o ATRASADA): así se puede explicar cada diferencia entre
lo leído y lo aplicado, sin descartar nada en silencio.
"""

from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F
from pyspark.sql.types import IntegerType, StringType, StructField, StructType

from etl import esquemas as E
from etl import rutas

CLAVE_CITA = ["clinica_id", "cita_id"]

APLICADAS = StructType(
    [
        StructField("clinica_id", StringType()),
        StructField("cita_id", StringType()),
        StructField("version_aplicada", IntegerType()),
        StructField("anio_mes_anterior", StringType()),
    ]
)


def versiones_aplicadas(spark: SparkSession, data_root) -> DataFrame:
    """(clinica_id, cita_id, version_aplicada, anio_mes_anterior) de lo que ya está PUBLICADO en fact_cita. Se lee de los
    archivos visibles, con el esquema del contrato 2; sin hecho publicado, es vacío.

    La unicidad de (clinica_id, cita_id) en el hecho la valida la publicación; aun así se agrupa aquí para que una
    violación no multiplique filas en el join."""
    ruta = rutas.tabla(data_root, "fact_cita")
    if not rutas.tiene_datos(ruta):
        return spark.createDataFrame([], APLICADAS)
    return (
        spark.read.schema(E.FACT_CITA)
        .parquet(str(ruta))
        .groupBy(*CLAVE_CITA)
        .agg(
            F.max("version_aplicada").alias("version_aplicada"),
            F.max("anio_mes_atencion").alias("anio_mes_anterior"),
        )
    )


def clasificar(citas: DataFrame, aplicadas: DataFrame) -> DataFrame:
    """Las citas válidas (esquemas.CITA_NORMALIZADA) con tres columnas más: `version_aplicada` y `anio_mes_anterior`
    (lo que el hecho tenía, nulos si la cita es nueva) y `clasificacion`.

    Ganadora de la ejecución: la de mayor versión; si empatan, la del lote más reciente. Las copias empatadas son el
    mismo estado confirmado (una versión del OLTP no cambia después de confirmarse), así que el desempate solo hace el
    resultado determinista. Los criterios finales solo deciden entre copias que el OLTP nunca produciría (misma versión
    y mismo lote, contenido distinto): primero actualizada_en, y después TODAS las demás columnas, igual que `vigentes`.
    Así solo empatan dos filas idénticas, y entre idénticas da lo mismo cuál gane: el resultado no depende del orden en
    que Spark leyó los archivos."""
    resto = [
        F.col(c).asc_nulls_last()
        for c in citas.columns
        if c not in (*CLAVE_CITA, "version", "lote_id", "actualizada_en")
    ]
    orden = Window.partitionBy(*CLAVE_CITA).orderBy(
        F.col("version").desc(), F.col("lote_id").desc(), F.col("actualizada_en").desc(), *resto
    )
    misma_cita = Window.partitionBy(*CLAVE_CITA)

    df = (
        citas.withColumn("_n", F.row_number().over(orden))
        .withColumn("_max_ejecucion", F.max("version").over(misma_cita))
        .join(aplicadas, CLAVE_CITA, "left")
    )

    cambia_el_hecho = (F.col("_n") == 1) & (
        F.col("version_aplicada").isNull() | (F.col("version") > F.col("version_aplicada"))
    )
    # La versión que va a quedar en el hecho: la mayor entre la de esta ejecución y la ya aplicada.
    vigente = F.greatest(F.col("_max_ejecucion"), F.coalesce(F.col("version_aplicada"), F.lit(0)))
    clasificacion = (
        F.when(cambia_el_hecho, F.lit(E.APLICADA))
        .when(F.col("version") < vigente, F.lit(E.ATRASADA))
        .otherwise(F.lit(E.REPETIDA))
    )

    return df.select(
        *E.CITA_NORMALIZADA.fieldNames(),
        "version_aplicada",
        "anio_mes_anterior",
        clasificacion.alias("clasificacion")
    )


def cambios(clasificadas: DataFrame) -> DataFrame:
    """Lo que cambia el hecho (esquemas.CAMBIO): una fila por cita, la ganadora, solo si su versión es nueva."""
    return clasificadas.where(F.col("clasificacion") == E.APLICADA).select(*E.CAMBIO.fieldNames())


def vigentes(df: DataFrame, clave: str) -> DataFrame:
    """Una fila por clave de negocio: la de la instantánea más reciente (mayor lote_id). Es la deduplicación de las
    dimensiones, que no tienen versión: cada lote trae su instantánea completa. Si un mismo lote repitiera la clave con
    atributos distintos, el resto de las columnas desempata, para que el resultado no dependa del orden de lectura.
    """
    otras = [F.col(c) for c in df.columns if c not in (clave, "lote_id")]
    orden = Window.partitionBy(clave).orderBy(F.col("lote_id").desc(), *otras)
    return df.withColumn("_n", F.row_number().over(orden)).where(F.col("_n") == 1).drop("_n")
