"""Las tablas de control del warehouse (contrato 2, sección 4): etl_lote, etl_publicacion y etl_ultima_carga.

Son de pocas filas y se reescriben completas en un solo archivo. El archivo nuevo aparece ANTES de borrar el anterior, y
siempre con otro nombre:

- una falla entre los dos pasos deja filas repetidas, nunca una tabla sin su historia. `_leer` las resuelve: la carga
  más reciente de cada clave gana;
- en etl_ultima_carga, dos filas bloquean las consultas igual que PUBLICANDO (el candado exige exactamente una);
- una consulta que ya había planeado leer el archivo anterior falla al no encontrarlo. Si el nombre se repitiera, una
  consulta planeada a mitad del intercambio podría leer DISPONIBLE y devolver medio lote.

Las marcas de tiempo se pasan como texto ISO 8601 en UTC y las convierte Spark (la sesión está en UTC): así no dependen de
la zona de Python.
"""

import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F
from pyspark.sql.types import StringType, StructField, StructType, TimestampType

from etl import esquemas as E
from etl import rutas

DISPONIBLE, PUBLICANDO = "DISPONIBLE", "PUBLICANDO"
APLICADO, PENDIENTE, FALLIDO = "APLICADO", "PENDIENTE", "FALLIDO"
PREPARADA, PUBLICADA, REVERTIDA = "PREPARADA", "PUBLICADA", "REVERTIDA"


def ahora() -> str:
    return datetime.now(timezone.utc).isoformat()


def _filas(spark: SparkSession, tabla: str, filas: list[dict]) -> DataFrame:
    esquema = E.TABLAS[tabla]
    texto = StructType(
        [
            StructField(
                c.name, StringType() if isinstance(c.dataType, TimestampType) else c.dataType
            )
            for c in esquema.fields
        ]
    )
    df = spark.createDataFrame([tuple(f.get(c.name) for c in esquema.fields) for f in filas], texto)
    return df.select(*[F.col(c.name).cast(c.dataType).alias(c.name) for c in esquema.fields])


def _leer(
    spark: SparkSession, data_root: Path, tabla: str, clave: list[str], orden: str
) -> DataFrame:
    ruta = rutas.tabla(data_root, tabla)
    if not rutas.tiene_datos(ruta):
        return spark.createDataFrame([], E.TABLAS[tabla])
    ventana = Window.partitionBy(*clave).orderBy(F.col(orden).desc_nulls_last())
    return (
        spark.read.schema(E.TABLAS[tabla])
        .parquet(str(ruta))
        .withColumn("_n", F.row_number().over(ventana))
        .where("_n = 1")
        .drop("_n")
    )


def _reemplazar(data_root: Path, tabla: str, df: DataFrame) -> None:
    destino = rutas.tabla(data_root, tabla)
    temporal = rutas.warehouse(data_root).parent / f"_control_{tabla}"
    df.coalesce(1).write.mode("overwrite").parquet(str(temporal))
    destino.mkdir(parents=True, exist_ok=True)
    anteriores = [p for p in destino.iterdir() if p.is_file()]
    for parte in temporal.glob("*.parquet"):
        os.replace(parte, destino / f"{uuid.uuid4().hex}.parquet")
    for anterior in anteriores:
        anterior.unlink()
    shutil.rmtree(temporal)


def _guardar(
    spark: SparkSession,
    data_root: Path,
    tabla: str,
    clave: list[str],
    orden: str,
    filas: list[dict],
) -> None:
    """Inserta o reemplaza las filas por su clave."""
    if not filas:
        return
    nuevas = _filas(spark, tabla, filas)
    anteriores = _leer(spark, data_root, tabla, clave, orden).join(
        nuevas.select(*clave), clave, "left_anti"
    )
    _reemplazar(data_root, tabla, anteriores.select(*nuevas.columns).unionByName(nuevas))


# ---------------------------------------------------------------- etl_lote


def _lotes(spark: SparkSession, data_root: Path) -> DataFrame:
    return _leer(spark, data_root, "etl_lote", ["lote_id"], "terminado_en")


def aplicados(spark: SparkSession, data_root: Path) -> set[str]:
    filas = (
        _lotes(spark, data_root)
        .where(F.col("estado_aplicacion") == APLICADO)
        .select("lote_id")
        .collect()
    )
    return {f.lote_id for f in filas}


def registrar_lotes(spark: SparkSession, data_root: Path, filas: list[dict], estado: str) -> None:
    """`filas`: una por lote, con las columnas de etl_lote menos el estado y el fin. Un intento que no terminó
    (PENDIENTE o FALLIDO) no le quita el APLICADO a un lote que se estaba reprocesando: sus datos siguen publicados.
    """
    if estado != APLICADO:
        ya = aplicados(spark, data_root)
        filas = [f for f in filas if f["lote_id"] not in ya]
    _guardar(
        spark,
        data_root,
        "etl_lote",
        ["lote_id"],
        "terminado_en",
        [{**f, "estado_aplicacion": estado, "terminado_en": ahora()} for f in filas],
    )


# ---------------------------------------------------------------- etl_publicacion


def registrar_particiones(
    spark: SparkSession, data_root: Path, lote_id: str, particiones: list[str], estado: str
) -> None:
    _guardar(
        spark,
        data_root,
        "etl_publicacion",
        ["lote_id", "particion"],
        "actualizado_en",
        [
            {"lote_id": lote_id, "particion": p, "estado": estado, "actualizado_en": ahora()}
            for p in particiones
        ],
    )


# ---------------------------------------------------------------- etl_ultima_carga


def ultima_carga(spark: SparkSession, data_root: Path) -> dict | None:
    """{ultimo_lote_id, completada_en} de la última carga completa, o None si todavía no hubo ninguna."""
    ruta = rutas.tabla(data_root, "etl_ultima_carga")
    if not rutas.tiene_datos(ruta):
        return None
    fila = (
        spark.read.schema(E.ETL_ULTIMA_CARGA)
        .parquet(str(ruta))
        .where(F.col("ultimo_lote_id").isNotNull())
        .orderBy(F.col("completada_en").desc())
        .select("ultimo_lote_id", F.col("completada_en").cast("string").alias("completada_en"))
        .first()
    )
    return fila.asDict() if fila else None


def estado_capa(spark: SparkSession, data_root: Path, estado: str, carga: dict | None) -> None:
    """Deja una sola fila con este estado. Sin ninguna carga completa, DISPONIBLE no tiene nada que anunciar: la tabla
    queda vacía, que también bloquea."""
    filas = (
        [] if carga is None and estado == DISPONIBLE else [{**(carga or {}), "estado_capa": estado}]
    )
    _reemplazar(data_root, "etl_ultima_carga", _filas(spark, "etl_ultima_carga", filas))
