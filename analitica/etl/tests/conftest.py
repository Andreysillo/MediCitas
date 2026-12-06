"""Pruebas del ETL: Spark en modo local, sin warehouse ni metastore. Cada prueba usa una carpeta temporal como DATA_ROOT.

Los lotes de control los escribe el mismo generador que documenta los resultados esperados
(analitica/conjunto_control/generar_control.py): las pruebas comparan contra lo calculado a mano en
docs/etapa2/04-conjunto-control.md, no contra otro cálculo de Spark.
"""

import hashlib
import importlib.util
import json
import os
import shutil
from pathlib import Path

import pytest

from etl import esquemas as E
from etl import rutas
from etl.sesion import crear_sesion

# analitica/etl/tests -> analitica. En el contenedor, /opt/analitica/etl/tests -> /opt/analitica.
GENERADOR = Path(
    os.getenv(
        "GENERADOR_CONTROL",
        Path(__file__).resolve().parents[2] / "conjunto_control" / "generar_control.py",
    )
)


def _importar_generador():
    spec = importlib.util.spec_from_file_location("generar_control", GENERADOR)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


gc = _importar_generador()

LOTE1, LOTE2, LOTE3 = (lote[0] for lote in gc.LOTES)


@pytest.fixture(scope="session")
def spark():
    os.environ.setdefault("SPARK_SHUFFLE_PARTITIONS", "2")
    sesion = crear_sesion("pruebas-etl")
    yield sesion
    sesion.stop()


@pytest.fixture
def data_root(tmp_path) -> Path:
    return tmp_path


@pytest.fixture
def control(data_root) -> Path:
    """Los tres lotes del conjunto de control, listos en crudo/lotes/."""
    destino = data_root / "crudo" / "lotes"
    for lote in gc.LOTES:
        gc.escribir_lote(destino, *lote)
    return data_root


def linea(fila) -> str:
    """Una fila tal como la escribe el generador (y el extractor): JSON en una línea, UTF-8 sin escapar."""
    return fila if isinstance(fila, str) else json.dumps(fila, ensure_ascii=False)


def escribir_lote(
    data_root: Path,
    lote: str,
    citas,
    clinicas=None,
    profesionales=None,
    servicios=None,
    carpeta: str = "lotes",
    **manifiesto
) -> Path:
    """Un lote con manifiesto correcto en crudo/<carpeta>/<lote>. Las filas pueden ser dict o texto ya armado (para
    líneas que no son JSON). Lo que se pase en `manifiesto` reemplaza sus campos (para probar manifiestos dañados).
    """
    destino = data_root / "crudo" / carpeta / lote
    destino.mkdir(parents=True)
    archivos = []
    for nombre, filas in (
        ("citas.jsonl", citas),
        ("clinicas.jsonl", gc.CLINICAS if clinicas is None else clinicas),
        ("profesionales.jsonl", gc.PROFESIONALES if profesionales is None else profesionales),
        ("servicios.jsonl", gc.SERVICIOS if servicios is None else servicios),
    ):
        contenido = "".join(linea(f) + "\n" for f in filas).encode("utf-8")
        (destino / nombre).write_bytes(contenido)
        archivos.append(
            {
                "nombre": nombre,
                "registros": len(filas),
                "sha256": hashlib.sha256(contenido).hexdigest(),
            }
        )
    datos = {
        "lote_id": lote,
        "esquema_version": 1,
        "tipo": "INCREMENTAL",
        "ventana": {"desde": "2026-12-01T00:00:00.000000Z", "corte": "2026-12-02T00:00:00.000000Z"},
        "extraido_en": "2026-12-02T00:00:01.000000Z",
        "archivos": archivos,
        "estado": "LISTO",
        **manifiesto,
    }
    (destino / "_MANIFEST.json").write_text(json.dumps(datos, indent=2), encoding="utf-8")
    return destino


def publicar_simulado(spark, data_root: Path, transformacion) -> None:
    """Sustituto MÍNIMO de la publicación (tarea posterior), solo para encadenar ejecuciones en las pruebas.

    Reemplaza cada partición afectada de fact_cita por la del staging (o la retira si quedó vacía) y hace visibles la
    cuarentena y las dimensiones del staging. No es atómico ni tiene diario ni respaldo: eso es justamente lo que
    agrega la publicación real."""
    if transformacion.staging is None:
        return
    hecho = rutas.tabla(data_root, "fact_cita")
    for entrada in transformacion.resumen["particiones"]:
        visible = hecho / entrada["particion"]
        shutil.rmtree(visible, ignore_errors=True)
        if entrada["filas"]:
            shutil.copytree(transformacion.staging / "fact_cita" / entrada["particion"], visible)

    # Las tablas que se reconstruyen completas (cuarentena y dimensiones) se reemplazan por su versión del staging.
    for preparada in transformacion.staging.iterdir():
        if preparada.is_dir() and (
            preparada.name == "etl_cuarentena" or preparada.name.startswith("dim_")
        ):
            visible = rutas.tabla(data_root, preparada.name)
            shutil.rmtree(visible, ignore_errors=True)
            shutil.copytree(preparada, visible)


def leer_hecho_simulado(spark, data_root: Path) -> set[tuple]:
    """(cita_id, estado, version_aplicada) de cada fila del hecho publicado."""
    filas = (
        spark.read.schema(E.FACT_CITA).parquet(str(rutas.tabla(data_root, "fact_cita"))).collect()
    )
    return {(f.cita_id, f.estado, f.version_aplicada) for f in filas}
