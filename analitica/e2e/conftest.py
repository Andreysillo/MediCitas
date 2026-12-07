"""Pruebas de punta a punta de la Etapa 2 (CA3, CA5, CA6 y las de Persona B que necesiten la pila completa).

Corren DENTRO de una pila desechable (scripts/olap/pruebas-e2e.ps1 o scripts/olap/pruebas-e2e.sh): otro proyecto de compose, con sus propios
volúmenes, que empieza con el warehouse vacío y se borra al terminar. Así cada prueba puede aplicar los lotes de control
uno por uno con el DAG real y mirar el antes y el después, sin tocar los datos de la pila principal.

Lo que ofrece este archivo a las pruebas:

    lotes_de_control         los 3 lotes del conjunto de control (docs/olap/04), escritos en /data/crudo/lotes
    airflow.ejecutar(conf)   dispara una ejecución del DAG con esos parámetros y espera a que termine
    spark_sql(sql)           consulta el warehouse por el Spark Thrift Server, como Superset
    superset(usuario)        una sesión de Superset de esa cuenta; .consultar(dataset, ...) pasa por su RLS y su caché
"""

import json
import os
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest
import requests
from pyhive import hive

# Estas pruebas cambian el warehouse: contra la pila principal borrarían o mezclarían datos reales.
if os.environ.get("MEDICITAS_PILA") != "pruebas":
    pytest.exit(
        "Las pruebas de punta a punta solo corren en la pila desechable: usar .\\scripts\\olap\\pruebas-e2e.ps1 "
        "(o bash scripts/olap/pruebas-e2e.sh).",
        returncode=2,
    )

DAG = "medicitas_etl"
LOTES = Path(os.getenv("DATA_ROOT", "/data")) / "crudo" / "lotes"
CONTROL = ("L20261125T000000Z", "L20261220T000000Z", "L20261222T000000Z")
GENERADOR_CONTROL = Path("/opt/analitica/conjunto_control/generar_control.py")


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "tras_reiniciar: corre en la segunda fase de pruebas-e2e, después de reiniciar "
        "Spark, Hive Metastore y Superset (test_reinicio.py)",
    )


@pytest.fixture(scope="session")
def lotes_de_control() -> tuple[str, ...]:
    """Los lotes de control en la zona cruda, como si los hubiera dejado el extractor. Solo se escriben si faltan."""
    if not all((LOTES / lote / "_MANIFEST.json").exists() for lote in CONTROL):
        subprocess.run(
            [sys.executable, str(GENERADOR_CONTROL), str(LOTES)], check=True, capture_output=True
        )
    return CONTROL


# ---------- Airflow ----------


@dataclass
class Ejecucion:
    run_id: str
    estado: str  # success o failed
    tareas: dict[str, str]  # task_id -> estado final (success, failed, upstream_failed, ...)
    _airflow: "Airflow"

    def salida(self, tarea: str) -> str | None:
        """Lo que la tarea dejó en XCom: la última línea que imprimió (06-dag.md, sección 4)."""
        r = self._airflow.sesion.get(
            f"{self._airflow.url}/dags/{DAG}/dagRuns/{self.run_id}/taskInstances/{tarea}"
            "/xcomEntries/return_value",
            timeout=30,
        )
        return r.json()["value"] if r.ok else None

    def json(self, tarea: str) -> dict:
        return json.loads(self.salida(tarea))


class Airflow:
    def __init__(self):
        self.url = "http://airflow-webserver:8080/api/v1"
        self.sesion = requests.Session()
        self.sesion.auth = ("admin", os.environ["AIRFLOW_ADMIN_PASSWORD"])

    def _api(self, metodo: str, ruta: str, **kw) -> dict:
        r = self.sesion.request(metodo, f"{self.url}/{ruta}", timeout=30, **kw)
        r.raise_for_status()
        return r.json()

    def dag(self) -> dict:
        """El DAG tal como lo registró el scheduler. En una pila recién levantada puede tardar en aparecer."""
        limite = time.monotonic() + 180
        while True:
            r = self.sesion.get(f"{self.url}/dags/{DAG}", timeout=30)
            if r.ok:
                return r.json()
            if time.monotonic() > limite:
                r.raise_for_status()
            time.sleep(5)

    def ejecutar(self, conf: dict, limite_s: int = 1500) -> Ejecucion:
        """Una ejecución manual del DAG con estos parámetros, hasta que termina (bien o mal). En la pila de pruebas el
        DAG no tiene programación, así que despausarlo no lanza nada más que esto."""
        self.dag()
        self._api(
            "PATCH", f"dags/{DAG}", params={"update_mask": "is_paused"}, json={"is_paused": False}
        )
        run_id = f"e2e__{uuid.uuid4().hex[:12]}"
        self._api("POST", f"dags/{DAG}/dagRuns", json={"dag_run_id": run_id, "conf": conf})
        limite = time.monotonic() + limite_s
        while (estado := self._api("GET", f"dags/{DAG}/dagRuns/{run_id}")["state"]) not in (
            "success",
            "failed",
        ):
            if time.monotonic() > limite:
                raise TimeoutError(
                    f"la ejecución {run_id} no terminó en {limite_s} s (estado {estado})"
                )
            time.sleep(5)
        instancias = self._api("GET", f"dags/{DAG}/dagRuns/{run_id}/taskInstances")[
            "task_instances"
        ]
        return Ejecucion(run_id, estado, {t["task_id"]: t["state"] for t in instancias}, self)


@pytest.fixture(scope="session")
def airflow() -> Airflow:
    return Airflow()


# ---------- Spark SQL ----------


@pytest.fixture(scope="session")
def spark_sql():
    """Consulta el warehouse por el Spark Thrift Server (el mismo camino que Superset). Devuelve las filas como tuplas.

    Una conexión por consulta, como Superset: cada sesión del Thrift Server recuerda la lista de archivos de las tablas
    que ya leyó, y el REFRESH TABLE de `publicar` llega desde otra sesión. Una conexión larga leería archivos que la
    publicación siguiente ya reemplazó."""

    def consultar(sql: str) -> list[tuple]:
        conexion = hive.connect(host="spark-thrift", port=10000)
        try:
            cursor = conexion.cursor()
            cursor.execute(sql)
            return cursor.fetchall() if cursor.description else []
        finally:
            conexion.close()

    return consultar


# ---------- Superset ----------


class Superset:
    URL = "http://superset:8088"

    def __init__(self, usuario: str, clave: str, datasets: dict[str, int] | None = None):
        self.usuario, self.clave = usuario, clave
        self._entrar()
        # Una cuenta de clínica no puede listar datasets: los ids los pasa la sesión de admin.
        self.datasets = (
            datasets
            if datasets is not None
            else {
                d["table_name"]: d["id"]
                for d in self.sesion.get(f"{self.URL}/api/v1/dataset/", timeout=30).json()["result"]
            }
        )

    def _entrar(self) -> None:
        self.sesion = requests.Session()
        r = self.sesion.post(
            f"{self.URL}/api/v1/security/login",
            timeout=30,
            json={"username": self.usuario, "password": self.clave, "provider": "db"},
        )
        r.raise_for_status()
        self.sesion.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
        r = self.sesion.get(f"{self.URL}/api/v1/security/csrf_token/", timeout=30)
        r.raise_for_status()
        self.sesion.headers.update({"X-CSRFToken": r.json()["result"], "Referer": self.URL})

    def pedir(self, metodo: str, ruta: str, **kw) -> requests.Response:
        """Una llamada a /api/v1/<ruta> con esta cuenta. Todas pasan por aquí: el token de Superset vence a los 15 min y
        la sesión de admin dura toda la suite, así que ante un 401 se vuelve a entrar y se repite.
        """
        r = self.sesion.request(metodo, f"{self.URL}/api/v1/{ruta}", timeout=120, **kw)
        if r.status_code == 401:
            self._entrar()
            r = self.sesion.request(metodo, f"{self.URL}/api/v1/{ruta}", timeout=120, **kw)
        return r

    def consultar(
        self,
        dataset: str,
        columnas: list[str],
        metricas: list[str],
        filtros: list[dict] = (),
        forzar: bool = True,
    ) -> list[dict]:
        """Lo mismo que pide un gráfico: pasa por el RLS de la cuenta y, con forzar=False, por la caché."""
        cuerpo = {
            "datasource": {"id": self.datasets[dataset], "type": "table"},
            "force": forzar,
            "queries": [
                {
                    "columns": columnas,
                    "metrics": metricas,
                    "filters": list(filtros),
                    "row_limit": 10000,
                }
            ],
        }
        r = self.pedir("POST", "chart/data", json=cuerpo)
        r.raise_for_status()
        return r.json()["result"][0]["data"]


@pytest.fixture(scope="session")
def superset():
    """superset("admin") o superset("norte-admin"): una sesión de esa cuenta (contraseñas del .env)."""
    admin = Superset("admin", os.environ["SUPERSET_ADMIN_PASSWORD"])

    def sesion(usuario: str) -> Superset:
        if usuario == "admin":
            return admin
        return Superset(usuario, os.environ["SUPERSET_CLINICAS_PASSWORD"], admin.datasets)

    return sesion
