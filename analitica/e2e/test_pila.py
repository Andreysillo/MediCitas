"""La pila desechable está lista para las pruebas de punta a punta: lotes de control, Thrift Server, Superset y el DAG.

No dependen de que el ETL esté completo: comprueban la infraestructura que usan las pruebas CA.
"""

import json

from conftest import LOTES


def test_los_lotes_de_control_estan_listos_en_la_zona_cruda(lotes_de_control):
    manifiestos = [
        json.loads((LOTES / lote / "_MANIFEST.json").read_text(encoding="utf-8"))
        for lote in lotes_de_control
    ]
    assert [m["estado"] for m in manifiestos] == ["LISTO"] * 3
    assert [m["tipo"] for m in manifiestos] == ["INICIAL", "INCREMENTAL", "INCREMENTAL"]


def test_el_thrift_server_responde_en_utc(spark_sql):
    assert spark_sql("SELECT current_timezone()") == [("UTC",)]


def test_superset_tiene_los_datasets_y_las_cuentas_de_clinica(superset):
    assert {"citas_indicadores", "ultima_carga"} <= set(superset("admin").datasets)
    norte = superset("norte-admin")
    assert norte.pedir("GET", "dashboard/indicadores").status_code == 200


def test_en_la_pila_de_pruebas_el_dag_no_tiene_programacion(airflow):
    # Si la tuviera, al despausarlo Airflow lanzaría una ejecución que extrae del OLTP y ensucia las pruebas.
    assert airflow.dag()["schedule_interval"] is None


def test_una_ejecucion_manual_corre_hasta_el_final_y_reporta_cada_tarea(airflow):
    # Un periodo sin lotes: no aplica nada, así que no cambia lo que vean las pruebas siguientes.
    ejecucion = airflow.ejecutar({"extraer": False, "desde": "2030-01-01", "hasta": "2030-01-01"})
    assert ejecucion.estado in ("success", "failed")
    assert set(ejecucion.tareas) == {
        "recuperar",
        "extraer",
        "elegir_lotes",
        "transformar",
        "validar",
        "publicar",
        "invalidar_cache",
    }
    # extraer es de Persona A y no depende del ETL: con extraer = false no toca el OLTP y lo dice en su línea JSON.
    assert ejecucion.tareas["extraer"] == "success"
    assert ejecucion.json("extraer") == {"estado": "OMITIDO"}
