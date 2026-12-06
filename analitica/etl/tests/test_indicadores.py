"""Las cuatro consultas Spark SQL de los indicadores (E2-9, CA6): analitica/spark/consultas/*.sql.

Los esperados son los de docs/etapa2/04-conjunto-control.md (4.1 a 4.4), calculados a mano. Se ejecutan los archivos tal
como se entregan, contra las tablas registradas por nombre en el catálogo de la sesión.
"""

from pathlib import Path

import pytest

from conftest import LOTE1, LOTE2, LOTE3, gc
from etl import control as tablas_control
from etl.catalogo import Catalogo
from etl.publicacion import publicar
from etl.transformar import transformar
from etl.validacion import validar

CONSULTAS = Path(__file__).resolve().parents[2] / "spark" / "consultas"
B, C, D = "b_ausentismo", "c_cancelacion", "d_anticipacion"
NOV, DIC, ENE = "2026-11", "2026-12", "2027-01"

# (b ausentismo %, c cancelación %, d anticipación h). None = sin datos.
FINAL = {  # 4.1
    ("norte", NOV): (33.33, 25.00, 96.00),
    ("norte", DIC): (33.33, 20.00, 173.60),
    ("sur", NOV): (33.33, 0.00, 56.00),
    ("sur", DIC): (0.00, 50.00, 252.00),
    ("andina", NOV): (None, None, None),
    ("andina", DIC): (None, 0.00, 199.00),
}
TRAS_LOTE_2 = {**FINAL, ("norte", DIC): (50.00, 20.00, 173.60)}  # 4.2
TRAS_LOTE_1 = {  # 4.3
    ("norte", NOV): (50.00, 25.00, 96.00),
    ("norte", DIC): (None, 0.00, 314.00),
    ("sur", NOV): (33.33, 0.00, 56.00),
    ("sur", DIC): (None, 0.00, 312.00),
    ("andina", NOV): (None, None, None),
    ("andina", DIC): (None, 0.00, 302.00),
}
PERIODO_VACIO = {(clinica, ENE): (None, None, None) for clinica in ("norte", "sur", "andina")}

ESTADOS_FINAL = {  # 4.1 a)
    ("norte", NOV): {"ATENDIDA": 2, "AUSENTE": 1, "CANCELADA": 1, "REPROGRAMADA": 1},
    ("norte", DIC): {"ATENDIDA": 2, "AUSENTE": 1, "CANCELADA": 1, "RESERVADA": 1},
    ("sur", NOV): {"ATENDIDA": 2, "AUSENTE": 1},
    ("sur", DIC): {"ATENDIDA": 1, "CANCELADA": 1},
    ("andina", NOV): {"REPROGRAMADA": 1},
    ("andina", DIC): {"RESERVADA": 2},
}
P1, P2, P6 = "Dr. Andrés Solano", "Dra. María Jiménez", "Dra. Laura Méndez"
POR_PROFESIONAL = {  # 4.4
    (NOV, P1): (33.33, 0.00, 112.00),
    (NOV, P2): (None, 100.00, 48.00),
    (DIC, P1): (100.00, 50.00, 180.00),
    (DIC, P2): (0.00, 0.00, 218.00),
    (DIC, P6): (None, 0.00, 72.00),
}
ESTADOS_POR_PROFESIONAL = {
    (NOV, P1): {"ATENDIDA": 2, "AUSENTE": 1},
    (NOV, P2): {"CANCELADA": 1, "REPROGRAMADA": 1},
    (DIC, P1): {"AUSENTE": 1, "CANCELADA": 1},
    (DIC, P2): {"ATENDIDA": 2},
    (DIC, P6): {"RESERVADA": 1},
}


class CatalogoDeSesion(Catalogo):
    """El mismo DDL que en el metastore, en el catálogo de la sesión. Sin Thrift Server: el REFRESH es local."""

    def refrescar(self, tablas):
        for tabla in tablas:
            self.spark.sql(f"REFRESH TABLE medicitas_dw.{tabla}")


def _consulta(spark, archivo, desde=NOV, hasta=ENE, clinica="todas", desglose="total"):
    for variable, valor in {
        "desde": desde,
        "hasta": hasta,
        "clinica": clinica,
        "desglose": desglose,
    }.items():
        spark.conf.set(variable, valor)
    return spark.sql((CONSULTAS / f"{archivo}.sql").read_text(encoding="utf-8"))


def _consultar(spark, archivo, **filtros):
    return _consulta(spark, archivo, **filtros).collect()


def _tasas(spark, clave=("clinica", "mes"), **filtros):
    """clave -> (b, c, d). La última columna de cada consulta es el indicador."""
    resultado = {}
    for archivo in (B, C, D):
        for fila in _consultar(spark, archivo, **filtros):
            valor = None if fila[-1] is None else float(fila[-1])
            resultado.setdefault(tuple(fila[c] for c in clave), []).append(valor)
    return {k: tuple(v) for k, v in resultado.items()}


def _estados(spark, clave=("clinica", "mes"), **filtros):
    resultado = {}
    for fila in _consultar(spark, "a_citas_por_estado", **filtros):
        resultado.setdefault(tuple(fila[c] for c in clave), {})[fila.estado] = fila.citas
    return resultado


@pytest.fixture(scope="module")
def tras_cada_lote(spark, tmp_path_factory):
    """Publica los tres lotes de control en orden. Devuelve las tasas que se leían después de cada uno; el warehouse
    queda en el estado final para las demás pruebas."""
    raiz = tmp_path_factory.mktemp("indicadores")
    for lote in gc.LOTES:
        gc.escribir_lote(raiz / "crudo" / "lotes", *lote)
    catalogo = CatalogoDeSesion(spark, raiz)
    tasas = {}
    for lote in (LOTE1, LOTE2, LOTE3):
        transformar(spark, raiz, [lote])
        validar(spark, raiz, [lote])
        publicar(spark, raiz, [lote], catalogo)
        tasas[lote] = _tasas(spark)
    yield raiz, catalogo, tasas
    spark.sql("DROP DATABASE medicitas_dw CASCADE")


def test_coinciden_con_el_control_tras_cada_lote(tras_cada_lote):
    """Incluye los denominadores nulos (andina en noviembre) y el periodo vacío (enero): sin datos, no cero."""
    _, _, tasas = tras_cada_lote
    assert tasas[LOTE1] == {**TRAS_LOTE_1, **PERIODO_VACIO}
    assert tasas[LOTE2] == {**TRAS_LOTE_2, **PERIODO_VACIO}
    assert tasas[LOTE3] == {**FINAL, **PERIODO_VACIO}


def test_citas_por_estado(spark, tras_cada_lote):
    """Un mes sin citas no tiene filas, y REPROGRAMADA va separada de CANCELADA."""
    assert _estados(spark) == ESTADOS_FINAL


def test_filtro_por_clinica_y_periodo(spark, tras_cada_lote):
    assert _tasas(spark, clinica="sur", desde=DIC, hasta=DIC) == {("sur", DIC): FINAL["sur", DIC]}
    assert _estados(spark, clinica="sur", desde=DIC, hasta=DIC) == {
        ("sur", DIC): ESTADOS_FINAL["sur", DIC]
    }


@pytest.mark.parametrize("archivo", ["a_citas_por_estado", B, C, D])
def test_solo_lee_las_particiones_del_periodo(spark, tras_cada_lote, archivo):
    for desde, carpetas in ((DIC, 1), (NOV, 2)):
        plan = (
            _consulta(spark, archivo, desde=desde, hasta=DIC)
            ._jdf.queryExecution()
            .executedPlan()
            .toString()
        )
        [lectura] = [
            linea for linea in plan.splitlines() if "FileScan" in linea and "fact_cita" in linea
        ]
        assert f"InMemoryFileIndex({carpetas} paths)" in lectura


def test_desglose_por_profesional(spark, tras_cada_lote):
    filtros = {
        "clave": ("mes", "desglose"),
        "clinica": "norte",
        "hasta": DIC,
        "desglose": "profesional",
    }
    assert _tasas(spark, **filtros) == POR_PROFESIONAL
    assert _estados(spark, **filtros) == ESTADOS_POR_PROFESIONAL


def test_desglose_por_servicio(spark, tras_cada_lote):
    """En sur cada profesional atiende un solo servicio: B05 (S3, 192 h) y B04 (S4, 312 h), de la sección 2."""
    assert _tasas(
        spark, clave=("desglose",), clinica="sur", desde=DIC, hasta=DIC, desglose="servicio"
    ) == {
        ("Consulta general",): (0.00, 0.00, 192.00),
        ("Consulta dermatológica",): (None, 100.00, 312.00),
    }


def test_durante_una_publicacion_no_devuelven_nada(spark, tras_cada_lote):
    raiz, catalogo, _ = tras_cada_lote
    carga = tablas_control.ultima_carga(spark, raiz)
    tablas_control.estado_capa(spark, raiz, tablas_control.PUBLICANDO, carga)
    catalogo.refrescar(["etl_ultima_carga"])
    try:
        assert _tasas(spark) == {} and _estados(spark) == {}
    finally:
        tablas_control.estado_capa(spark, raiz, tablas_control.DISPONIBLE, carga)
        catalogo.refrescar(["etl_ultima_carga"])
