"""El catálogo (Hive Metastore) y el aviso al Spark Thrift Server (05-publicacion-recuperacion.md, pasos 7 y 8).

El DDL está en analitica/spark/ddl/medicitas_dw.sql; una prueba comprueba que coincide con esquemas.TABLAS, el esquema con
que se leen y escriben los archivos.

Las particiones de fact_cita se registran comparando el disco con el catálogo: se agregan las que tienen carpeta y se
quitan las que ya no. Es la misma operación al publicar y al revertir, y repetirla no cambia nada.
"""

import os
from pathlib import Path

from pyspark.sql import SparkSession

from etl import esquemas as E
from etl import rutas

DDL = Path(__file__).resolve().parents[2] / "spark" / "ddl" / "medicitas_dw.sql"


class SinCatalogo:
    """Para un warehouse que no es el registrado: las pruebas y el experimento de rendimiento (otro DATA_ROOT)."""

    def crear_tablas(self) -> None: ...

    def sincronizar_particiones(self) -> None: ...

    def refrescar(self, tablas: list[str]) -> None: ...


class Catalogo:
    def __init__(self, spark: SparkSession, data_root: Path):
        self.spark = spark
        self.data_root = data_root

    def crear_tablas(self) -> None:
        ddl = DDL.read_text(encoding="utf-8").replace(
            "${warehouse}", str(rutas.warehouse(self.data_root))
        )
        for sentencia in ddl.split(";"):
            if sentencia.strip():
                self.spark.sql(sentencia)

    def sincronizar_particiones(self) -> None:
        for tabla, columna in E.PARTICION.items():
            nombre = f"{rutas.BASE_DE_DATOS}.{tabla}"
            registradas = {
                fila[0] for fila in self.spark.sql(f"SHOW PARTITIONS {nombre}").collect()
            }
            en_disco = {p.name for p in rutas.tabla(self.data_root, tabla).glob(f"{columna}=*")}
            for accion, particiones in (
                ("ADD IF NOT EXISTS", en_disco - registradas),
                ("DROP IF EXISTS", registradas - en_disco),
            ):
                for particion in sorted(particiones):
                    valor = particion.split("=", 1)[1]
                    self.spark.sql(f"ALTER TABLE {nombre} {accion} PARTITION ({columna}='{valor}')")

    def refrescar(self, tablas: list[str]) -> None:
        """El Thrift Server es otro proceso y recuerda la lista de archivos de cada tabla. Si no responde, esto falla y
        la publicación no termina: las consultas siguen bloqueadas en vez de leer una lista vieja.
        """
        from pyhive import hive  # solo hace falta donde hay Thrift Server

        conexion = hive.connect(host=os.getenv("SPARK_THRIFT_HOST", "spark-thrift"), port=10000)
        try:
            cursor = conexion.cursor()
            for tabla in tablas:
                cursor.execute(f"REFRESH TABLE {rutas.BASE_DE_DATOS}.{tabla}")
        finally:
            conexion.close()


def registrar(catalogo: Catalogo | SinCatalogo) -> dict:
    """Crea en el metastore lo que falte, sin tocar los archivos. Sirve en una instalación nueva (las tablas existen,
    vacías) y para rehacer el catálogo a partir de los Parquet si se pierde."""
    if isinstance(catalogo, SinCatalogo):
        raise RuntimeError(
            "no hay metastore para este DATA_ROOT: correr este comando en airflow-scheduler"
        )
    catalogo.crear_tablas()
    catalogo.sincronizar_particiones()
    return {"estado": "OK", "tablas": sorted(E.TABLAS)}


def abrir(spark: SparkSession, data_root: Path) -> Catalogo | SinCatalogo:
    """El catálogo, si la sesión usa Hive y este DATA_ROOT es el del warehouse configurado (spark.sql.warehouse.dir). Con
    otro DATA_ROOT, registrar particiones mezclaría sus datos con los del dashboard."""
    if spark.conf.get("spark.sql.catalogImplementation") != "hive":
        return SinCatalogo()
    configurado = spark.conf.get("spark.sql.warehouse.dir").removeprefix("file:")
    return (
        Catalogo(spark, data_root)
        if Path(configurado) == Path(data_root) / "warehouse"
        else SinCatalogo()
    )
