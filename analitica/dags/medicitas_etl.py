"""DAG del pipeline analítico de MediCitas (E2-6). Diseño completo: docs/olap/06-dag.md.

    recuperar ──┐
                ├──► elegir_lotes ──► transformar ──► validar ──► publicar ──► invalidar_cache
    extraer ────┘

- `extraer` es el extractor de analitica/extraccion (Persona A). `recuperar`, `transformar`, `validar` y `publicar` son
  los jobs de Spark de analitica/etl (Persona B), con la interfaz de 06-dag.md, sección 4.
- `invalidar_cache` borra la caché de Superset de los datasets del dashboard (cache_superset.py), para que la siguiente
  consulta lea la carga nueva.
- Cada comando imprime como última línea un JSON con su resultado. BashOperator lo guarda en XCom: así `validar` y
  `publicar` reciben la lista de lotes que resolvió `transformar`, y cada ejecución deja sus métricas registradas.
- Una tarea que falla tras sus reintentos queda en rojo, y las siguientes quedan `upstream_failed`: nunca aparentan éxito.
"""

import json
import os
from datetime import datetime, timedelta
from pathlib import Path

from airflow import DAG
from airflow.models.param import Param
from airflow.operators.bash import BashOperator
from airflow.operators.python import PythonOperator

import cache_superset
import seleccion

LOTES = Path(os.getenv("DATA_ROOT", "/data")) / "crudo" / "lotes"

# Cada hora, salvo que el entorno diga "ninguna": la pila de pruebas de punta a punta solo corre ejecuciones manuales,
# porque al despausar el DAG Airflow lanzaría enseguida una programada que extrae del OLTP (scripts/olap/pruebas-e2e.ps1).
PROGRAMACION = os.getenv("MEDICITAS_DAG_PROGRAMACION", "@hourly")


def lotes_de(salida_json: str) -> str:
    """Filtro de las plantillas: de la línea JSON de `transformar`, la lista de lotes como "L1,L2". Si `transformar`
    no imprimió un JSON válido, esto falla y la tarea que lo usa queda en rojo, que es lo correcto.
    """
    return ",".join(json.loads(salida_json)["lotes"])


def elegir_lotes(params: dict) -> str:
    return seleccion.argumentos(LOTES, params["lotes"], params["desde"], params["hasta"])


with DAG(
    dag_id="medicitas_etl",
    description="OLTP → lotes crudos → Spark → warehouse Parquet",
    schedule=None if PROGRAMACION == "ninguna" else PROGRAMACION,
    start_date=datetime(2026, 11, 1),
    # Sin ponerse al día con las horas en que estuvo apagado: cada ejecución ya aplica todo lo pendiente (06, sección 2).
    catchup=False,
    # Nunca dos ejecuciones a la vez: dos extracciones o dos publicaciones simultáneas corromperían la carga (E2-6).
    max_active_runs=1,
    default_args={
        "retries": 2,
        "retry_delay": timedelta(seconds=30),
        # Una tarea colgada termina en falla en vez de retener la ejecución para siempre.
        "execution_timeout": timedelta(minutes=30),
    },
    params={
        "extraer": Param(
            True,
            type="boolean",
            description="false: no extrae, solo aplica lotes que ya existen (control o reproceso)",
        ),
        "lotes": Param(
            [],
            type="array",
            items={"type": "string", "pattern": seleccion.PATRON_LOTE.pattern},
            description="Lotes a aplicar aunque ya estén aplicados. Vacío: los pendientes",
        ),
        "desde": Param(
            None,
            type=["null", "string"],
            format="date",
            description="Reaplica los lotes con corte desde este día (AAAA-MM-DD, UTC)",
        ),
        "hasta": Param(
            None, type=["null", "string"], format="date", description="... hasta este día, incluido"
        ),
    },
    user_defined_filters={"lotes": lotes_de},
    tags=["medicitas", "etapa2"],
) as dag:

    # Solo toca el warehouse: si una publicación quedó a medias, la revierte (05, sección 6).
    recuperar = BashOperator(task_id="recuperar", bash_command="python -m etl recuperar")

    # Solo lee el OLTP, con el rol app_extractor. Con `extraer = false` no hace nada y lo deja dicho en su línea JSON.
    extraer = BashOperator(
        task_id="extraer",
        bash_command=(
            "{% if params.extraer %}"
            'DATABASE_URL="$DATABASE_URL_EXTRACTOR" python -m extraccion'
            "{% else %}"
            "echo '{\"estado\": \"OMITIDO\"}'"
            "{% endif %}"
        ),
    )

    # Si los parámetros están mal, reintentar no los arregla: falla una vez y avisa.
    elegir = PythonOperator(task_id="elegir_lotes", python_callable=elegir_lotes, retries=0)

    transformar = BashOperator(
        task_id="transformar",
        bash_command="python -m etl transformar {{ ti.xcom_pull(task_ids='elegir_lotes') }}",
    )

    # validar y publicar trabajan sobre los lotes que transformar resolvió (también cuando fue `--pendientes`).
    validar = BashOperator(
        task_id="validar",
        bash_command='python -m etl validar --lotes "{{ ti.xcom_pull(task_ids=\'transformar\') | lotes }}"',
    )
    publicar = BashOperator(
        task_id="publicar",
        bash_command='python -m etl publicar --lotes "{{ ti.xcom_pull(task_ids=\'transformar\') | lotes }}"',
    )

    # Si Superset no responde, la tarea queda en rojo para que se vea; los datos ya están publicados y la caché vence
    # sola en 10 minutos (10-superset.md, sección 5).
    invalidar_cache = PythonOperator(
        task_id="invalidar_cache", python_callable=cache_superset.invalidar
    )

    [recuperar, extraer] >> elegir >> transformar >> validar >> publicar >> invalidar_cache
