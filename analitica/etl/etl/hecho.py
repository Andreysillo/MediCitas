"""fact_cita: reconstruir solo las particiones afectadas (E2-8, contrato 2 sección 3, 05-publicacion-recuperacion.md).

Parquet no actualiza filas: para cambiar una cita hay que reescribir su partición entera. Se reescriben solo las que
algo cambia, y cada una COMPLETA, en el staging:

    afectadas = { anio_mes_atencion de cada cambio }                 la partición donde la cita va a vivir
              ∪ { anio_mes_anterior de cada cambio }                 donde vivía, si se mudó (E2-8)
              ∪ { partición de cada cita publicada cuya sucesora cambia }

    nueva(p)  = filas publicadas de p  SIN las citas que cambian    (se copian tal cual: ninguna desaparece)
              ∪ cambios cuyo mes es p

Los cambios ya son una fila por cita y solo versiones nuevas (versiones.cambios): la regla "gana la versión mayor; si
empatan, se queda la que estaba" ya se aplicó al clasificar. Quitar las citas que cambian de TODAS las afectadas es lo
que mueve una cita: sale de la anterior y entra en la nueva, sin quedar dos veces ni ninguna.

Una partición afectada puede quedar VACÍA (su única cita se mudó): no se escribe nada para ella y el resumen la reporta
con `filas = 0`, para que la publicación la retire en vez de dejar la copia vieja visible.

`cita_sucesora_id`: la cita que reprograma a esta. La calcula el ETL a partir de `cita_origen_id` de las demás (en el
OLTP es única e inmutable, migraciones 004 y 007). Si la sucesora llega en un lote y la original ya estaba publicada en
otra partición, esa partición también se reescribe, aunque la original no venga en el lote.
"""

from pathlib import Path

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from etl import esquemas as E
from etl import rutas
from etl.dimensiones import TABLAS, clave_sustituta

TABLA = "fact_cita"
COLUMNA = "anio_mes_atencion"
CLAVE_CITA = ["clinica_id", "cita_id"]

BANDERAS = {
    "RESERVADA": "es_reservada",
    "ATENDIDA": "es_atendida",
    "AUSENTE": "es_ausente",
    "CANCELADA": "es_cancelada",
    "REPROGRAMADA": "es_reprogramada",
}


def particion(mes: str) -> str:
    """El nombre de la carpeta de una partición, igual que en el diario de publicación."""
    return f"{COLUMNA}={mes}"


def publicado(spark: SparkSession, data_root: Path) -> DataFrame:
    ruta = rutas.tabla(data_root, TABLA)
    if not rutas.tiene_datos(ruta):
        return spark.createDataFrame([], E.FACT_CITA)
    return spark.read.schema(E.FACT_CITA).parquet(str(ruta))


def sucesoras(anterior: DataFrame, cambios: DataFrame) -> DataFrame:
    """(clinica_id, cita_id, _sucesora): para cada cita, la que la reprograma, mirando el hecho como quedará (lo
    publicado que no cambia ∪ los cambios). La original y su sucesora son de la misma clínica (llave foránea del OLTP).
    En el OLTP hay como máximo una por cita; si llegaran dos, la menor, para que el resultado sea determinista.
    """

    def con_origen(df):
        return df.where(F.col("cita_origen_id").isNotNull()).select(
            "clinica_id", "cita_id", "cita_origen_id"
        )

    quedan = con_origen(anterior).join(cambios.select(*CLAVE_CITA), CLAVE_CITA, "left_anti")
    return (
        quedan.unionByName(con_origen(cambios))
        .groupBy("clinica_id", F.col("cita_origen_id").alias("_origen"))
        .agg(F.min("cita_id").alias("_sucesora"))
        .withColumnRenamed("_origen", "cita_id")
    )


def _claves(staging: Path, spark: SparkSession) -> dict[str, DataFrame]:
    """clave de negocio -> clave sustituta, de las dimensiones que se publicarán junto con este hecho (las del staging,
    que ya incluyen los miembros inferidos). Sin la fila -1: su clave de negocio es nula y no se une con nada.
    """
    claves = {}
    for entidad, tabla in TABLAS.items():
        clave, sk = E.CLAVE[entidad], clave_sustituta(entidad)
        claves[entidad] = F.broadcast(
            spark.read.schema(E.DIM[entidad])
            .parquet(str(staging / tabla))
            .where(F.col(clave).isNotNull())
            .select(clave, sk)
        )
    return claves


def filas_nuevas(cambios: DataFrame, claves: dict[str, DataFrame]) -> DataFrame:
    """Los cambios con la forma de fact_cita (sin `cita_sucesora_id`, que se agrega después).

    Las claves se buscan con un join izquierdo: si una faltara, la fila queda con la clave nula en vez de desaparecer, y
    la validación del staging (contrato 2, sección 5) detiene la publicación."""
    df = cambios
    for entidad, dim in claves.items():
        df = df.join(dim, E.CLAVE[entidad], "left")
    return df.select(
        "cita_id",
        "clinica_id",
        "clinica_key",
        "profesional_key",
        "servicio_key",
        "fecha_creacion_key",
        "fecha_atencion_key",
        "fecha_cierre_key",
        "estado",
        "cita_origen_id",
        *[
            (F.col("estado") == estado).cast("int").alias(bandera)
            for estado, bandera in BANDERAS.items()
        ],
        F.col("cita_origen_id").isNotNull().cast("int").alias("es_por_reprogramacion"),
        "anticipacion_horas",
        "duracion_minutos",
        "creada_en",
        F.col("inicio").alias("inicio_programado"),
        "cerrada_en",
        F.col("version").alias("version_aplicada"),
        "lote_id",
        F.current_timestamp().alias("cargado_en"),
        COLUMNA,
    )


def afectadas(anterior: DataFrame, cambios: DataFrame, mapa: DataFrame) -> list[str]:
    """Los meses de las particiones que hay que reescribir, en una sola consulta."""
    por_cambio = cambios.select(F.col(COLUMNA).alias("mes")).unionByName(
        cambios.where(F.col("anio_mes_anterior").isNotNull()).select(
            F.col("anio_mes_anterior").alias("mes")
        )
    )
    # Una cita publicada que no viene en el lote, pero cuya sucesora sí: su fila cambia, y con ella su partición.
    por_sucesora = (
        anterior.join(cambios.select(*CLAVE_CITA), CLAVE_CITA, "left_anti")
        .join(mapa, CLAVE_CITA)
        .where(~F.col("_sucesora").eqNullSafe(F.col("cita_sucesora_id")))
        .select(F.col(COLUMNA).alias("mes"))
    )
    return sorted(f.mes for f in por_cambio.unionByName(por_sucesora).distinct().collect())


def construir(
    anterior: DataFrame, cambios: DataFrame, claves: dict[str, DataFrame]
) -> tuple[list[str], DataFrame]:
    """(meses afectados, filas completas de esas particiones). Las filas tienen el esquema de esquemas.FACT_CITA."""
    mapa = sucesoras(anterior, cambios)
    meses = afectadas(anterior, cambios, mapa)

    # Filtro por la columna de partición: Spark solo lee las carpetas de los meses afectados.
    conservadas = (
        anterior.where(F.col(COLUMNA).isin(*meses))
        .join(cambios.select(*CLAVE_CITA), CLAVE_CITA, "left_anti")
        .join(mapa, CLAVE_CITA, "left")
        # Una sucesora ya registrada nunca se borra: cita_origen_id es inmutable en el OLTP.
        .withColumn("cita_sucesora_id", F.coalesce("_sucesora", "cita_sucesora_id"))
    )
    nuevas = (
        filas_nuevas(cambios, claves)
        .join(mapa, CLAVE_CITA, "left")
        .withColumn("cita_sucesora_id", F.col("_sucesora"))
    )

    columnas = E.FACT_CITA.fieldNames()
    return meses, conservadas.select(*columnas).unionByName(nuevas.select(*columnas))


def preparar(spark: SparkSession, data_root: Path, cambios: DataFrame, staging: Path) -> list[dict]:
    """Escribe en `<staging>/fact_cita/anio_mes_atencion=.../` las particiones afectadas, completas. Necesita las
    dimensiones ya preparadas en el mismo staging (dimensiones.preparar).

    Devuelve una entrada por partición afectada, en orden: `particion`, `filas` (0 = queda vacía: la publicación la
    retira) y `nueva` (no existe todavía en lo visible: revertirla es borrarla, 05-publicacion-recuperacion.md).
    """
    meses, filas = construir(publicado(spark, data_root), cambios, _claves(staging, spark))
    if not meses:
        return []

    destino = staging / TABLA
    # Un archivo por partición: repartition por la misma columna junta cada mes en una tarea.
    (filas.repartition(COLUMNA).write.mode("overwrite").partitionBy(COLUMNA).parquet(str(destino)))

    # Conteos de lo que quedó escrito. Un mes sin filas no tiene carpeta, y por eso cuenta 0.
    escritas = {}
    if rutas.tiene_datos(destino):
        escritas = {
            f[COLUMNA]: f["count"]
            for f in spark.read.schema(E.FACT_CITA)
            .parquet(str(destino))
            .groupBy(COLUMNA)
            .count()
            .collect()
        }
    visible = rutas.tabla(data_root, TABLA)
    return [
        {
            "particion": particion(mes),
            "filas": escritas.get(mes, 0),
            "nueva": not (visible / particion(mes)).exists(),
        }
        for mes in meses
    ]
