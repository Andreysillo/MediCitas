"""CA4, E2-8: interrumpir el ETL a mitad de su trabajo, con el metastore, el Thrift Server y Superset reales.

La extracción interrumpida (y los empates y la concurrencia del corte) la cubren las pruebas del extractor contra la base
real (analitica/extraccion/tests/test_extraccion.py). Aquí, lo que sigue: el ETL.

Preparación: el warehouse con los lotes de control (los deja test_conjunto_control.py; si este archivo se corre solo, los
aplica con el DAG) y un lote nuevo, escrito con el mismo generador, que agrega una cita en cada una de dos particiones
que ya existen (2026-11 y 2026-12) y una en una partición nueva (2027-01). Las fases corren con los mismos comandos que
llama el DAG (`python -m etl ...`, docs/etapa2/06-dag.md), desde este contenedor: así cada falla cae justo donde se quiere.
`FALLAR_TRAS_ENTRADA=<n>` hace que la publicación termine con error tras mover la entrada n de su diario
(docs/etapa2/05-publicacion-recuperacion.md, sección 7).

Resultado esperado: mientras una publicación está a medias, las cuatro consultas Spark SQL y todos los gráficos de
Superset devuelven cero filas, y la última carga dice "En actualizacion". Al recuperar, Spark SQL y Superset responden
exactamente lo mismo que antes. Al final el lote se publica una sola vez: las citas de antes siguen todas, y las nuevas
aparecen una vez.

Las pruebas comparten el estado y corren en el orden del archivo.
"""

import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import CONTROL, GENERADOR_CONTROL, LOTES
from test_conjunto_control import GRAFICOS, datos, por_spark_sql
from test_reinicio import foto

DATA_ROOT = Path(os.getenv("DATA_ROOT", "/data"))
LOTE = "L20261231T000000Z"
# Los comandos del DAG con el entorno de airflow-scheduler: el metastore y el Thrift Server de la pila.
ENTORNO = {**os.environ, "SPARK_CONF_DIR": "/opt/analitica/spark"}


def _generador():
    spec = importlib.util.spec_from_file_location("generar_control", GENERADOR_CONTROL)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


gc = _generador()
NUEVAS = {  # una cita nueva por partición; 2027-01 todavía no existe
    "2026-11": gc.cita(
        "A40",
        gc.C1,
        1,
        1,
        "2026-11-26T15:00",
        "2026-11-20T15:00",
        "ATENDIDA",
        2,
        "2026-11-26T16:00",
    ),
    "2026-12": gc.cita("A41", gc.C1, 2, 2, "2026-12-28T16:00", "2026-12-21T16:00"),
    "2027-01": gc.cita("A42", gc.C1, 1, 1, "2027-01-08T15:00", "2026-12-22T15:00"),
}
IDS_NUEVAS = {c["cita_id"] for c in NUEVAS.values()}


def etl(*argumentos: str, **entorno: str) -> tuple[int, dict | None]:
    """Un comando del DAG: código de salida y su última línea JSON (si terminó bien)."""
    r = subprocess.run(
        [sys.executable, "-m", "etl", *argumentos],
        env={**ENTORNO, **entorno},
        capture_output=True,
        text=True,
        timeout=900,
    )
    lineas = r.stdout.strip().splitlines()
    return r.returncode, (json.loads(lineas[-1]) if r.returncode == 0 and lineas else None)


def citas(spark_sql) -> set[tuple[str, str]]:
    return set(spark_sql("SELECT clinica_id, cita_id FROM medicitas_dw.fact_cita"))


def comparable(f: dict) -> dict:
    """La foto de CA1 sin los conteos de etl_lote y etl_publicacion: esas tablas registran el intento fallido."""
    return {
        **f,
        "filas": {t: n for t, n in f["filas"].items() if t not in ("etl_lote", "etl_publicacion")},
    }


def comprobar_bloqueado(spark_sql, superset) -> None:
    """Las consultas de los indicadores, por Spark SQL y por Superset, no devuelven nada: ni lo viejo ni lo nuevo."""
    assert por_spark_sql(spark_sql, hasta="2027-01") == {}
    admin = superset("admin")
    for titulo in GRAFICOS:
        if titulo.startswith("Última carga"):
            assert {f["estado_capa"] for f in datos(admin, titulo)} == {"En actualizacion"}
        else:
            assert datos(admin, titulo) == [], titulo


@pytest.fixture(scope="module")
def estado(lotes_de_control, airflow, spark_sql, superset) -> dict:
    if spark_sql("SELECT count(*) FROM medicitas_dw.fact_cita") == [(0,)]:
        assert airflow.ejecutar({"extraer": False, "lotes": list(CONTROL)}).estado == "success"
    if not (LOTES / LOTE / "_MANIFEST.json").exists():
        gc.escribir_lote(
            LOTES,
            LOTE,
            "INCREMENTAL",
            "2026-12-22T00:00",
            "2026-12-31T00:00",
            list(NUEVAS.values()),
            gc.PROFESIONALES + [gc.P6],
        )
    por_particion = dict(
        spark_sql("SELECT anio_mes_atencion, count(*) FROM medicitas_dw.fact_cita GROUP BY 1")
    )
    assert "2027-01" not in por_particion and {"2026-11", "2026-12"} <= set(por_particion)
    return {
        "antes": foto(spark_sql, superset),
        "citas_antes": citas(spark_sql),
        "por_particion": por_particion,
        "particiones_antes": spark_sql("SHOW PARTITIONS medicitas_dw.fact_cita"),
    }


def test_ca4_una_transformacion_interrumpida_se_repite_desde_cero(estado):
    """CA4, E2-6. `transformar` muere (SIGKILL) cuando ya escribió parte del staging. El reintento empieza de cero: no
    mezcla lo que dejó el intento anterior, y prepara las tres particiones del lote con una cita nueva cada una.
    """
    staging = DATA_ROOT / "warehouse" / "_staging" / LOTE
    # Un grupo de procesos propio: se mata Python y la JVM de Spark juntos, como cuando Airflow mata una tarea.
    proceso = subprocess.Popen(
        [sys.executable, "-m", "etl", "transformar", "--lotes", LOTE],
        env=ENTORNO,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    limite = time.monotonic() + 300
    while not (staging / "etl_cuarentena" / "_SUCCESS").exists():  # lo primero que escribe
        assert proceso.poll() is None, "transformar terminó antes de poder interrumpirlo"
        assert time.monotonic() < limite, "transformar no escribió nada en 5 minutos"
        time.sleep(0.2)
    os.killpg(proceso.pid, signal.SIGKILL)
    proceso.wait()
    assert not (staging / "metricas.json").exists()  # quedó a medias

    codigo, resumen = etl("transformar", "--lotes", LOTE)
    assert codigo == 0
    assert (resumen["leidos"], resumen["aplicados"]) == (3, 3)
    # Cada partición preparada completa: lo que ya tenía más su cita nueva, ni una fila de más por el intento anterior.
    antes = estado["por_particion"]
    assert {p["particion"]: (p["filas"], p["nueva"]) for p in resumen["particiones"]} == {
        f"anio_mes_atencion={mes}": (antes.get(mes, 0) + 1, mes not in antes) for mes in NUEVAS
    }
    assert etl("validar", "--lotes", LOTE)[0] == 0


@pytest.mark.parametrize("entrada", [1, 3], ids=["tras-reemplazar-noviembre", "tras-crear-enero"])
def test_ca4_una_publicacion_interrumpida_bloquea_las_consultas_hasta_revertir(
    estado, spark_sql, superset, entrada
):
    """CA4, E2-8, E2-9. La publicación muere tras mover la entrada 1 (noviembre ya reemplazado, diciembre no) o la 3 (la
    partición nueva de enero ya visible). Mientras tanto Spark SQL y Superset no devuelven nada. `recuperar` deja
    exactamente lo que había: las mismas citas, particiones, indicadores y gráficos."""
    codigo, _ = etl("publicar", "--lotes", LOTE, FALLAR_TRAS_ENTRADA=str(entrada))
    assert codigo != 0
    assert (DATA_ROOT / "control" / "publicacion_en_curso.json").exists()
    comprobar_bloqueado(spark_sql, superset)

    codigo, resultado = etl("recuperar")
    assert (codigo, resultado["accion"]) == (0, "REVERTIDA")
    assert comparable(foto(spark_sql, superset)) == comparable(estado["antes"])
    assert spark_sql("SHOW PARTITIONS medicitas_dw.fact_cita") == estado["particiones_antes"]
    assert spark_sql(
        f"SELECT estado_aplicacion FROM medicitas_dw.etl_lote WHERE lote_id = '{LOTE}'"
    ) == [("PENDIENTE",)]


def test_ca4_el_reintento_publica_el_lote_una_sola_vez_sin_perder_citas(
    estado, spark_sql, superset
):
    """CA4, E2-8. El reintento de `publicar` (el de Airflow, sin repetir transformar ni validar) termina bien. Ninguna
    cita de antes desapareció, las tres nuevas aparecen una vez, y la partición nueva quedó registrada.
    """
    codigo, resultado = etl("publicar", "--lotes", LOTE)
    assert (codigo, resultado["aplicados"]) == (0, 3)

    despues = citas(spark_sql)
    assert estado["citas_antes"] <= despues  # ninguna cita ajena desaparece
    assert {cita for _, cita in despues - estado["citas_antes"]} == IDS_NUEVAS
    assert spark_sql(
        "SELECT count(*), count(DISTINCT clinica_id, cita_id) FROM medicitas_dw.fact_cita"
    ) == [(len(despues), len(despues))]
    particiones = [p for (p,) in spark_sql("SHOW PARTITIONS medicitas_dw.fact_cita")]
    assert "anio_mes_atencion=2027-01" in particiones
    assert spark_sql(
        f"SELECT estado_aplicacion FROM medicitas_dw.etl_lote WHERE lote_id = '{LOTE}'"
    ) == [("APLICADO",)]
    assert {f["estado_capa"] for f in datos(superset("admin"), "Última carga")} == {"Disponible"}
    assert not (DATA_ROOT / "control" / "publicacion_en_curso.json").exists()
