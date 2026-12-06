"""Las tablas registradas en Hive Metastore se consultan por nombre desde una sesión nueva (E2-7, CA1).

Usa el catálogo de Hive de verdad, con su base de datos en una carpeta temporal (Derby) en vez de PostgreSQL. Registrar y
consultar corren en procesos distintos: lo único que comparten es el catálogo y los archivos, no hay vistas temporales.
"""

import json
import os
import subprocess
import sys

import pytest

from conftest import LOTE1, publicar_simulado
from etl import esquemas as E
from etl.transformar import transformar

# Lo que corre en la sesión nueva: solo Spark con Hive, sin importar nada del ETL.
SESION_NUEVA = """
import json
from pyspark.sql import SparkSession
spark = SparkSession.builder.master("local[2]").enableHiveSupport().getOrCreate()
tablas = [f.tableName for f in spark.sql("SHOW TABLES IN medicitas_dw").collect()]
print(json.dumps({
    "esquemas": {t: [(c.name, c.dataType.simpleString()) for c in spark.table(f"medicitas_dw.{t}").schema] for t in tablas},
    "filas": {t: spark.table(f"medicitas_dw.{t}").count() for t in tablas},
    "por_clinica": [tuple(f) for f in spark.sql('''
        SELECT c.identificador, f.anio_mes_atencion, count(*) FROM medicitas_dw.fact_cita f
        JOIN medicitas_dw.dim_clinica c ON c.clinica_key = f.clinica_key GROUP BY 1, 2 ORDER BY 1, 2''').collect()],
    "tipo": [f.data_type for f in spark.sql("DESCRIBE EXTENDED medicitas_dw.fact_cita").collect() if f.col_name == "Type"],
}))
"""


@pytest.fixture
def entorno(data_root, tmp_path):
    """El entorno de airflow-scheduler (SPARK_CONF_DIR y DATA_ROOT), con el catálogo en una carpeta temporal."""
    conf = tmp_path / "conf"
    conf.mkdir()
    (conf / "spark-defaults.conf").write_text(
        f"""
spark.sql.session.timeZone UTC
spark.ui.enabled false
spark.sql.warehouse.dir {data_root}/warehouse
spark.hadoop.javax.jdo.option.ConnectionURL jdbc:derby:;databaseName={tmp_path}/metastore;create=true
spark.hadoop.datanucleus.schema.autoCreateAll true
spark.hadoop.hive.metastore.schema.verification false
""",
        encoding="utf-8",
    )
    return {**os.environ, "SPARK_CONF_DIR": str(conf), "DATA_ROOT": str(data_root)}


def _proceso(entorno, carpeta, *argumentos):
    r = subprocess.run(
        [sys.executable, *argumentos], env=entorno, cwd=carpeta, capture_output=True, text=True
    )
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_consultar_por_nombre_desde_una_sesion_nueva(spark, control, entorno, tmp_path):
    # En una instalación nueva las tablas existen, vacías.
    assert _proceso(entorno, tmp_path, "-m", "etl", "registrar") == {
        "estado": "OK",
        "tablas": sorted(E.TABLAS),
    }
    vacio = _proceso(entorno, tmp_path, "-c", SESION_NUEVA)
    assert vacio["filas"] == dict.fromkeys(E.TABLAS, 0)
    # El DDL entregado es exactamente el esquema con que el ETL escribe los archivos.
    assert vacio["esquemas"] == {
        t: [[c.name, c.dataType.simpleString()] for c in esquema.fields]
        for t, esquema in E.TABLAS.items()
    }
    assert vacio["tipo"] == ["EXTERNAL"]

    # Con datos, registrar de nuevo agrega las particiones que hay en el disco.
    publicar_simulado(spark, control, transformar(spark, control, [LOTE1]))
    _proceso(entorno, tmp_path, "-m", "etl", "registrar")
    lleno = _proceso(entorno, tmp_path, "-c", SESION_NUEVA)
    assert lleno["filas"]["fact_cita"] == 13  # 4.5 del conjunto de control
    assert lleno["por_clinica"] == [
        ["andina", "2026-11", 1],
        ["andina", "2026-12", 1],
        ["norte", "2026-11", 5],
        ["norte", "2026-12", 2],
        ["sur", "2026-11", 3],
        ["sur", "2026-12", 1],
    ]
