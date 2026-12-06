"""La tabla etl_cuarentena: los registros rechazados de cada lote, con su motivo y la línea original (E2-5, CA5).

Es pequeña (solo rechazos), así que se reconstruye completa, igual que las dimensiones:

    nueva = (cuarentena publicada SIN las filas de los lotes de esta ejecución)  ∪  (rechazos de esta ejecución)

Reemplazar las filas de un lote, en vez de agregarlas, es lo que la hace idempotente: reprocesar el lote 2 deja otra vez
sus tres rechazos, no seis (CA3). Y si una regla de validación cambia, reprocesar el lote deja los motivos nuevos.

La tabla nueva se escribe en el staging; hacerla visible es parte de la publicación (05-publicacion-recuperacion.md),
junto con el hecho y las dimensiones: así nunca se ve la cuarentena de un lote cuyo hecho todavía no se publicó.
"""

from pathlib import Path

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from etl import esquemas as E
from etl import rutas

TABLA = "etl_cuarentena"


def publicada(spark: SparkSession, data_root: Path) -> DataFrame:
    ruta = rutas.tabla(data_root, TABLA)
    if not rutas.tiene_datos(ruta):
        return spark.createDataFrame([], E.CUARENTENA)
    return spark.read.schema(E.CUARENTENA).parquet(str(ruta))


def combinar(anterior: DataFrame, rechazos: DataFrame, lotes: list[str]) -> DataFrame:
    return anterior.where(~F.col("lote_id").isin(*lotes)).unionByName(rechazos)


def preparar(
    spark: SparkSession, data_root: Path, rechazos: DataFrame, lotes: list[str], destino: Path
) -> None:
    """Escribe en `destino` (dentro del staging) la cuarentena completa que quedará visible al publicar."""
    # Un solo archivo: son pocas filas, y muchos archivos diminutos solo harían más lentas las lecturas.
    (
        combinar(publicada(spark, data_root), rechazos, lotes)
        .coalesce(1)
        .write.mode("overwrite")
        .parquet(str(destino))
    )
