"""CA1, E2-7, E2-11. Tras reiniciar el Thrift Server de Spark, Hive Metastore y Superset no se pierde nada.

Preparación: el warehouse con los lotes de control (los que dejó test_conjunto_control.py; si se corre solo, los aplica
con el DAG). Se toma una foto de lo que responden Spark SQL y Superset y se guarda en el volumen de datos.

Las dos pruebas corren en dos fases que lanza pruebas-e2e.ps1 (o .sh), porque reiniciar servicios es cosa de Docker y
este contenedor no tiene acceso a Docker:
  1. con todas las demás pruebas: `test_ca1_antes_de_reiniciar_...` guarda la foto;
  2. el script reinicia hive-metastore, spark-thrift y superset SIN volver a correr registrar-warehouse ni superset-init:
     lo que aparezca después tiene que venir del catálogo y de los metadatos persistidos, no de volver a crearlos;
  3. `test_ca1_tras_reiniciar_...` (marca tras_reiniciar) toma la foto otra vez con sesiones nuevas y la compara.

Resultado esperado: la misma foto. Mismas tablas registradas, filas, particiones y hechos; mismos indicadores; los mismos
gráficos y datasets en Superset, con los mismos datos para admin y para norte-admin (su RLS sigue aplicándose), y el
dashboard sigue abriendo.
"""

import json
import os
from pathlib import Path

import pytest

from conftest import CONTROL
from test_conjunto_control import GRAFICOS, datos, por_spark_sql

FOTO = Path(os.getenv("DATA_ROOT", "/data")) / "e2e" / "foto_antes_de_reiniciar.json"


def foto(spark_sql, superset) -> dict:
    admin, norte = superset("admin"), superset("norte-admin")
    tablas = sorted(t for _, t, _ in spark_sql("SHOW TABLES IN medicitas_dw"))

    def nombres(ruta: str) -> list[str]:
        """Los títulos de los gráficos, datasets o dashboards que Superset tiene guardados."""
        r = admin.sesion.get(f"{admin.URL}/api/v1/{ruta}/?q=(page_size:100)", timeout=30)
        r.raise_for_status()
        campo = {"chart": "slice_name", "dataset": "table_name", "dashboard": "dashboard_title"}[ruta]
        return sorted(fila[campo] for fila in r.json()["result"])

    resultado = {
        "filas": {t: spark_sql(f"SELECT count(*) FROM medicitas_dw.{t}")[0][0] for t in tablas},
        "particiones": [p for (p,) in spark_sql("SHOW PARTITIONS medicitas_dw.fact_cita")],
        "hechos": repr(spark_sql("SELECT * FROM medicitas_dw.fact_cita ORDER BY clinica_id, cita_id")),
        "indicadores": repr(sorted(por_spark_sql(spark_sql).items())),
        "superset": {ruta: nombres(ruta) for ruta in ("chart", "dataset", "dashboard")},
        "graficos_admin": {t: sorted(map(repr, datos(admin, t))) for t in GRAFICOS},
        "graficos_norte": {t: sorted(map(repr, datos(norte, t))) for t in GRAFICOS},
        "dashboard_norte": norte.sesion.get(f"{norte.URL}/api/v1/dashboard/indicadores", timeout=30).status_code,
    }
    return json.loads(json.dumps(resultado))   # como queda al leerla del archivo: listas en vez de tuplas


def test_ca1_antes_de_reiniciar_se_guarda_lo_que_responden_spark_sql_y_superset(lotes_de_control, airflow, spark_sql,
                                                                                superset):
    if spark_sql("SELECT count(*) FROM medicitas_dw.fact_cita") == [(0,)]:
        assert airflow.ejecutar({"extraer": False, "lotes": list(CONTROL)}).estado == "success"
    antes = foto(spark_sql, superset)
    assert antes["filas"]["fact_cita"] > 0 and antes["dashboard_norte"] == 200
    assert len(antes["filas"]) == 9 and antes["superset"]["dashboard"]
    FOTO.parent.mkdir(exist_ok=True)
    FOTO.write_text(json.dumps(antes, ensure_ascii=False), encoding="utf-8")


@pytest.mark.tras_reiniciar
def test_ca1_tras_reiniciar_spark_metastore_y_superset_todo_sigue_igual(spark_sql, superset):
    if not FOTO.exists():
        pytest.fail("no hay foto de antes del reinicio: esta prueba la lanza pruebas-e2e después de la fase 1")
    assert foto(spark_sql, superset) == json.loads(FOTO.read_text(encoding="utf-8"))
