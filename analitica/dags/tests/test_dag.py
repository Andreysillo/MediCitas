"""Pruebas del DAG (E2-6): que carga, su forma, sus garantías de concurrencia y los comandos que genera.

No ejecutan Spark ni el extractor: comprueban lo que decide el DAG. Que una falla detiene las tareas siguientes lo
garantiza la regla por defecto de Airflow (all_success), que aquí se comprueba tarea por tarea.
"""

import json
from pathlib import Path

import pytest
from airflow.models import DagBag
from airflow.utils.trigger_rule import TriggerRule

CARPETA_DAGS = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def dag():
    bolsa = DagBag(dag_folder=str(CARPETA_DAGS), include_examples=False)
    assert bolsa.import_errors == {}, bolsa.import_errors
    return bolsa.get_dag("medicitas_etl")


def renderizar(dag, task_id, params=None, xcom=None):
    """El comando que correría la tarea, con los parámetros por defecto más `params`, y con `xcom` como lo que
    devolvieron las tareas anteriores."""

    class TareaFalsa:
        def xcom_pull(self, task_ids):
            return xcom[task_ids]

    contexto = {
        "params": {**{k: v.value for k, v in dag.params.items()}, **(params or {})},
        "ti": TareaFalsa(),
    }
    return dag.get_template_env().from_string(dag.get_task(task_id).bash_command).render(**contexto)


# ---------- Forma ----------


def test_tareas_y_dependencias(dag):
    assert sorted(dag.task_ids) == [
        "elegir_lotes",
        "extraer",
        "invalidar_cache",
        "publicar",
        "recuperar",
        "transformar",
        "validar",
    ]
    # recuperar y extraer, en paralelo; nada se aplica hasta que las dos terminaron.
    assert dag.get_task("recuperar").upstream_task_ids == set()
    assert dag.get_task("extraer").upstream_task_ids == set()
    assert dag.get_task("elegir_lotes").upstream_task_ids == {"recuperar", "extraer"}
    assert dag.get_task("transformar").upstream_task_ids == {"elegir_lotes"}
    assert dag.get_task("validar").upstream_task_ids == {"transformar"}
    assert dag.get_task("publicar").upstream_task_ids == {"validar"}
    # La caché de Superset se invalida solo DESPUÉS de publicar: antes, la siguiente consulta volvería a leer lo viejo.
    assert dag.get_task("invalidar_cache").upstream_task_ids == {"publicar"}


def test_una_falla_detiene_a_las_siguientes(dag):
    # all_success: una tarea solo corre si TODAS las anteriores terminaron bien. Si una falla, las siguientes quedan
    # upstream_failed en vez de aparentar éxito.
    assert all(t.trigger_rule == TriggerRule.ALL_SUCCESS for t in dag.tasks)


def test_una_ejecucion_a_la_vez_sin_ponerse_al_dia(dag):
    assert dag.max_active_runs == 1
    assert dag.catchup is False
    assert dag.schedule_interval == "@hourly"


def test_reintentos_y_limite_de_tiempo(dag):
    for tarea in dag.tasks:
        assert tarea.execution_timeout is not None, tarea.task_id
        if tarea.task_id != "elegir_lotes":
            assert tarea.retries == 2, tarea.task_id
    # Parámetros mal escritos no se arreglan reintentando.
    assert dag.get_task("elegir_lotes").retries == 0


def test_parametros_por_defecto(dag):
    assert {k: v.value for k, v in dag.params.items()} == {
        "extraer": True,
        "lotes": [],
        "desde": None,
        "hasta": None,
    }


# ---------- Comandos que genera ----------


def test_extraer_corre_el_extractor_con_su_rol(dag):
    comando = renderizar(dag, "extraer")
    assert 'DATABASE_URL="$DATABASE_URL_EXTRACTOR" python -m extraccion' in comando


def test_con_extraer_false_no_extrae(dag):
    comando = renderizar(dag, "extraer", {"extraer": False})
    assert "python -m extraccion" not in comando and "OMITIDO" in comando


def test_transformar_recibe_lo_que_eligio_elegir_lotes(dag):
    comando = renderizar(dag, "transformar", xcom={"elegir_lotes": '--lotes "L20261220T000000Z"'})
    assert comando == 'python -m etl transformar --lotes "L20261220T000000Z"'


@pytest.mark.parametrize("tarea", ["validar", "publicar"])
def test_validar_y_publicar_reciben_los_lotes_que_resolvio_transformar(dag, tarea):
    salida = json.dumps(
        {"estado": "LISTO", "lotes": ["L20261125T000000Z", "L20261220T000000Z"], "leidos": 28}
    )
    comando = renderizar(dag, tarea, xcom={"transformar": salida})
    assert comando == f'python -m etl {tarea} --lotes "L20261125T000000Z,L20261220T000000Z"'


def test_si_transformar_no_devolvio_json_la_tarea_siguiente_falla(dag):
    with pytest.raises(json.JSONDecodeError):
        renderizar(dag, "validar", xcom={"transformar": "algo que no es JSON"})
