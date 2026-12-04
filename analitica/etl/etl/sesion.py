"""La sesión de Spark de los jobs: modo local (sin clúster) y en UTC (contrato 2)."""

import os

from pyspark.sql import SparkSession

# Configuración que el resultado del ETL necesita para ser correcto. No es ajuste de rendimiento: cambiarla cambia datos.
CONFIG_OBLIGATORIA = {
    # Los TIMESTAMP son instantes en UTC; lo que depende de la hora local lo calcula el ETL con la zona de cada clínica.
    # Sin esto, date_format() y to_date() usarían la zona del contenedor.
    "spark.sql.session.timeZone": "UTC",
    # Con el valor por defecto (EXCEPTION), una fecha que el parser nuevo rechaza pero el antiguo aceptaba DETIENE el
    # job. CORRECTED la convierte en nulo, y ese nulo se reporta como `formato_invalido` en la cuarentena.
    "spark.sql.legacy.timeParserPolicy": "CORRECTED",
    # Con ANSI, un valor mal formado lanza un error en vez de dar nulo. La validación decide qué hacer con cada registro;
    # un solo registro malo no debe tumbar el lote entero.
    "spark.sql.ansi.enabled": "false",
}


def crear_sesion(nombre: str = "medicitas-etl", hive: bool = False) -> SparkSession:
    """`hive=True` conecta la sesión con el Hive Metastore (su dirección viene de analitica/spark/spark-defaults.conf)."""
    constructor = (
        SparkSession.builder
        .appName(nombre)
        .master(os.getenv("SPARK_MASTER", "local[*]"))
        # Los lotes son pequeños: 200 particiones de shuffle (el valor por defecto) solo agregarían tareas vacías.
        .config("spark.sql.shuffle.partitions", os.getenv("SPARK_SHUFFLE_PARTITIONS", "8"))
        .config("spark.ui.enabled", os.getenv("SPARK_UI", "false"))
    )
    for clave, valor in CONFIG_OBLIGATORIA.items():
        constructor = constructor.config(clave, valor)
    if hive:
        constructor = constructor.enableHiveSupport()
    spark = constructor.getOrCreate()
    # getOrCreate() puede devolver una sesión que ya existía con otra configuración: se vuelve a fijar lo obligatorio.
    for clave, valor in CONFIG_OBLIGATORIA.items():
        spark.conf.set(clave, valor)
    return spark
