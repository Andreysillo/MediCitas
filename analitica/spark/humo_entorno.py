"""Prueba de humo del entorno analítico (docs/etapa2/09-entorno.md): que las piezas se hablan entre sí.

    Spark (ETL) ──registra──► Hive Metastore ◄──consulta── Spark Thrift Server ◄── pyhive (Superset y la publicación)

Crea una base temporal con una tabla particionada, la consulta por el Thrift Server, le manda REFRESH TABLE y la borra
(también si algo falla). No toca medicitas_dw. Se corre con la pila levantada:

    docker compose exec airflow-scheduler python /opt/analitica/spark/humo_entorno.py
"""

import shutil
import sys

from pyhive import hive
from pyspark.sql import SparkSession

BASE = "humo_entorno"
RUTA = f"/data/warehouse/{BASE}.db"


def main() -> int:
    spark = SparkSession.builder.appName("humo-entorno").enableHiveSupport().getOrCreate()
    try:
        spark.sql(f"CREATE DATABASE IF NOT EXISTS {BASE} LOCATION '{RUTA}'")
        spark.sql(
            f"CREATE TABLE IF NOT EXISTS {BASE}.t (n INT, mes STRING) USING PARQUET PARTITIONED BY (mes) "
            f"LOCATION '{RUTA}/t'"
        )
        (
            spark.createDataFrame([(1, "2026-10"), (2, "2026-11")], "n int, mes string")
            .write.mode("overwrite")
            .partitionBy("mes")
            .parquet(f"{RUTA}/t")
        )
        spark.sql(
            f"ALTER TABLE {BASE}.t ADD IF NOT EXISTS PARTITION (mes='2026-10') PARTITION (mes='2026-11')"
        )

        cursor = hive.connect(host="spark-thrift", port=10000).cursor()
        cursor.execute(f"REFRESH TABLE {BASE}.t")
        cursor.execute(
            f"SELECT current_timezone(), mes, sum(n) FROM {BASE}.t GROUP BY mes ORDER BY mes"
        )
        filas = cursor.fetchall()
        esperado = [("UTC", "2026-10", 1), ("UTC", "2026-11", 2)]
        print("Thrift Server respondió:", filas)
        if filas != esperado:
            print(f"ERROR: se esperaba {esperado}", file=sys.stderr)
            return 1
        print("OK: Spark registra en el metastore y el Thrift Server lo consulta en UTC")
        return 0
    finally:
        spark.sql(f"DROP DATABASE IF EXISTS {BASE} CASCADE")
        shutil.rmtree(
            RUTA, ignore_errors=True
        )  # las tablas son externas: el DROP no borra los archivos
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
