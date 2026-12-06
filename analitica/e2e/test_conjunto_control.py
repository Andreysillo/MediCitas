"""CA3, CA5 y CA6 con el conjunto de control, de punta a punta (docs/etapa2/04-conjunto-control.md).

Preparación: la pila desechable, con el warehouse vacío. Cada lote entra por el DAG real (`extraer = false`); los
resultados se leen por el Thrift Server con las consultas de analitica/spark/consultas y por Superset con la definición
de cada gráfico exportado, igual que el dashboard.

Resultado esperado: las tablas 4.1 a 4.5 del doc 04, copiadas a mano aquí. Se calcularon a mano, no con otro programa.

Las pruebas comparten la pila y corren en el orden del archivo. Cada una pide el estado que necesita
(`carga.hasta(n)`), así que también se pueden correr solas, siempre que no pidan un estado anterior al actual.
"""

from collections import Counter
from pathlib import Path

import pytest
import yaml

from conftest import CONTROL

LOTE_1, LOTE_2, LOTE_3 = CONTROL
EXPORTACION = Path("/opt/analitica/superset/exportacion")
CONSULTAS = Path("/opt/analitica/spark/consultas")

# ---------- resultados esperados (doc 04, sección 4) ----------
# (clínica, mes) -> (citas por estado, ausentismo %, cancelación %, anticipación h). None = "sin datos".

TRAS_LOTE_3 = {  # tabla 4.1
    ("norte", "2026-11"): (
        {"ATENDIDA": 2, "AUSENTE": 1, "CANCELADA": 1, "REPROGRAMADA": 1},
        33.33,
        25.00,
        96.00,
    ),
    ("norte", "2026-12"): (
        {"ATENDIDA": 2, "AUSENTE": 1, "CANCELADA": 1, "RESERVADA": 1},
        33.33,
        20.00,
        173.60,
    ),
    ("sur", "2026-11"): ({"ATENDIDA": 2, "AUSENTE": 1}, 33.33, 0.00, 56.00),
    ("sur", "2026-12"): ({"ATENDIDA": 1, "CANCELADA": 1}, 0.00, 50.00, 252.00),
    ("andina", "2026-11"): ({"REPROGRAMADA": 1}, None, None, None),
    ("andina", "2026-12"): ({"RESERVADA": 2}, None, 0.00, 199.00),
}
TRAS_LOTE_2 = {  # tabla 4.2: igual que 4.1 salvo Norte en diciembre (A08 todavía RESERVADA)
    **TRAS_LOTE_3,
    ("norte", "2026-12"): (
        {"ATENDIDA": 1, "AUSENTE": 1, "CANCELADA": 1, "RESERVADA": 2},
        50.00,
        20.00,
        173.60,
    ),
}
TRAS_LOTE_1 = {  # tabla 4.3
    ("norte", "2026-11"): (
        {"ATENDIDA": 1, "AUSENTE": 1, "CANCELADA": 1, "REPROGRAMADA": 1, "RESERVADA": 1},
        50.00,
        25.00,
        96.00,
    ),
    ("norte", "2026-12"): ({"RESERVADA": 2}, None, 0.00, 314.00),
    ("sur", "2026-11"): ({"ATENDIDA": 2, "AUSENTE": 1}, 33.33, 0.00, 56.00),
    ("sur", "2026-12"): ({"RESERVADA": 1}, None, 0.00, 312.00),
    ("andina", "2026-11"): ({"REPROGRAMADA": 1}, None, None, None),
    ("andina", "2026-12"): ({"RESERVADA": 1}, None, 0.00, 302.00),
}
POR_PROFESIONAL_NORTE = (
    {  # tabla 4.4: (mes, profesional) -> (citas, ausentismo, cancelación, anticipación)
        ("2026-11", "Dr. Andrés Solano"): (3, 33.33, 0.00, 112.00),
        ("2026-11", "Dra. María Jiménez"): (2, None, 100.00, 48.00),
        ("2026-12", "Dr. Andrés Solano"): (2, 100.00, 50.00, 180.00),
        ("2026-12", "Dra. María Jiménez"): (2, 0.00, 0.00, 218.00),
        ("2026-12", "Dra. Laura Méndez"): (1, None, 0.00, 72.00),
    }
)
NOMBRES = {"Clínica Norte": "norte", "Clínica Sur": "sur", "Clínica Andina": "andina"}


def cid(codigo: str) -> str:
    """A05 -> el cita_id del generador de control (analitica/conjunto_control/generar_control.py, cid)."""
    letra = {"A": "a", "B": "b", "C": "c", "Q": "f"}[codigo[0]]
    return f"0a000000-0000-0000-0000-00000000{letra}{int(codigo[1:]):03d}"


def redondear(valores: dict) -> dict:
    """Superset devuelve 33.333…; las consultas Spark SQL, 33.33; el doc 04, 33,33. Se comparan con 2 decimales."""

    def r(v):
        if isinstance(v, tuple):
            return tuple(r(x) for x in v)
        if v is None or isinstance(v, dict):  # "sin datos", o las citas por estado (enteros)
            return v
        return round(float(v), 2)

    return {k: r(v) for k, v in valores.items()}


# ---------- la carga: los lotes de control por el DAG real ----------


class Carga:
    def __init__(self, airflow):
        self.airflow = airflow
        self.aplicados = 0
        self.ejecuciones = {}

    def aplicar(self, lote: str):
        ejecucion = self.airflow.ejecutar({"extraer": False, "lotes": [lote]})
        assert ejecucion.estado == "success", f"{lote}: {ejecucion.tareas}"
        self.ejecuciones[lote] = ejecucion
        return ejecucion

    def hasta(self, n: int) -> None:
        if self.aplicados > n:
            pytest.fail(
                f"esta prueba necesita el estado tras el lote {n}, pero ya se aplicó el {self.aplicados}: "
                "correr el archivo completo, en orden"
            )
        while self.aplicados < n:
            self.aplicar(CONTROL[self.aplicados])
            self.aplicados += 1


@pytest.fixture(scope="module")
def carga(lotes_de_control, airflow):
    return Carga(airflow)


# ---------- lo que se lee: Spark SQL y Superset ----------


def consulta(
    spark_sql, archivo: str, desde="2026-11", hasta="2026-12", desglose="total"
) -> list[tuple]:
    """Una de las cuatro consultas de los indicadores, con sus variables (docs/etapa2/11-indicadores.md)."""
    sql = (CONSULTAS / archivo).read_text(encoding="utf-8")
    for variable, valor in {
        "clinica": "todas",
        "desde": desde,
        "hasta": hasta,
        "desglose": desglose,
    }.items():
        sql = sql.replace("${%s}" % variable, valor)
    return spark_sql(sql.strip().rstrip(";"))


def por_spark_sql(spark_sql, **variables) -> dict:
    """(clínica, mes) -> (citas por estado, ausentismo, cancelación, anticipación), con las cuatro consultas."""
    estados = {}
    for clinica, mes, _, estado, citas in consulta(
        spark_sql, "a_citas_por_estado.sql", **variables
    ):
        estados.setdefault((clinica, mes), {})[estado] = citas
    tasas = [
        {(f[0], f[1]): f[-1] for f in consulta(spark_sql, archivo, **variables)}
        for archivo in ("b_ausentismo.sql", "c_cancelacion.sql", "d_anticipacion.sql")
    ]
    claves = set(estados) | set(tasas[0])
    return redondear({k: (estados.get(k, {}), *(t.get(k) for t in tasas)) for k in claves})


def _graficos() -> dict:
    datasets = {
        d["uuid"]: d["table_name"]
        for d in (
            yaml.safe_load(f.read_text(encoding="utf-8"))
            for f in EXPORTACION.glob("datasets/*/*.yaml")
        )
    }
    graficos = {}
    for archivo in EXPORTACION.glob("charts/*.yaml"):
        g = yaml.safe_load(archivo.read_text(encoding="utf-8"))
        graficos[g["slice_name"]] = (datasets[g["dataset_uuid"]], g["params"])
    return graficos


GRAFICOS = _graficos()


def grafico(nombre: str) -> tuple[str, dict]:
    """Por el comienzo del título: "b)" es "b) Tasa de ausentismo (%)"."""
    [encontrado] = [g for titulo, g in GRAFICOS.items() if titulo.startswith(nombre)]
    return encontrado


def datos(sesion, nombre: str, forzar=True, filtros=()) -> list[dict]:
    """Lo que Superset le entrega al gráfico: sus columnas (eje x y agrupación) y sus métricas, con el RLS de la cuenta."""
    dataset, p = grafico(nombre)
    columnas = ([p["x_axis"]] if p.get("x_axis") else []) + p["groupby"]
    return sesion.consultar(dataset, columnas, p["metrics"], list(filtros), forzar)


def tasa(sesion, letra: str, forzar=True) -> dict:
    """(clínica, mes) -> valor del gráfico b), c) o d)."""
    metrica = grafico(letra)[1]["metrics"][0]
    return {
        (NOMBRES[f["clinica"]], f["mes_atencion"]): f[metrica] for f in datos(sesion, letra, forzar)
    }


def comprobar_superset(sesion, esperado: dict) -> None:
    # a) agrupa por mes y estado: con la cuenta admin suma las tres clínicas.
    totales = Counter()
    for (_, mes), (estados, *_) in esperado.items():
        for estado, n in estados.items():
            totales[(mes, estado)] += n
    assert {(f["mes_atencion"], f["estado"]): f["citas"] for f in datos(sesion, "a)")} == dict(
        totales
    )
    for letra, i in (("b)", 1), ("c)", 2), ("d)", 3)):
        assert redondear(tasa(sesion, letra)) == redondear(
            {k: v[i] for k, v in esperado.items()}
        ), letra


def ultimo_lote(sesion, forzar=True) -> set[str]:
    return {f["ultimo_lote_id"] for f in datos(sesion, "Última carga", forzar)}


# ---------- las pruebas, en orden ----------


def test_antes_de_la_primera_carga_el_dashboard_muestra_sin_datos(superset):
    """E2-9, E2-11. Instalación nueva: las tablas existen vacías (registrar-warehouse) y cada gráfico responde sin filas,
    no con un error."""
    admin = superset("admin")
    for titulo in GRAFICOS:
        assert datos(admin, titulo) == [], titulo


def test_ca6_tras_el_lote_1_los_indicadores_coinciden_con_la_tabla_4_3(carga, spark_sql, superset):
    """CA6, E2-9. Carga inicial."""
    carga.hasta(1)
    assert por_spark_sql(spark_sql) == redondear(TRAS_LOTE_1)
    comprobar_superset(superset("admin"), TRAS_LOTE_1)


def test_ca5_los_registros_invalidos_quedan_en_cuarentena_con_su_motivo(carga, spark_sql):
    """CA5, E2-5. Q01 a Q03 del lote 2 (doc 04, sección 2): con motivo y la línea original, ninguno en el hecho."""
    carga.hasta(2)
    resumen = carga.ejecuciones[LOTE_2].json("transformar")
    assert (resumen["leidos"], resumen["validos"], resumen["rechazados"]) == (
        15,
        12,
        3,
    )  # tabla 4.5

    filas = spark_sql(
        f"SELECT clave, motivo, registro FROM medicitas_dw.etl_cuarentena WHERE lote_id = '{LOTE_2}'"
    )
    assert {(clave, motivo) for clave, motivo, _ in filas} == {
        (cid("Q01"), "estado_desconocido"),
        (cid("Q02"), "fin_antes_de_inicio"),
        (cid("Q03"), "campo_obligatorio_nulo"),
    }
    assert all(
        clave in registro for clave, _, registro in filas
    )  # la línea original, para explicar la diferencia
    invalidas = ", ".join(f"'{cid(q)}'" for q in ("Q01", "Q02", "Q03"))
    assert spark_sql(
        f"SELECT count(*) FROM medicitas_dw.fact_cita WHERE cita_id IN ({invalidas})"
    ) == [(0,)]


def test_ca6_tras_el_lote_2_los_indicadores_coinciden_con_la_tabla_4_2(carga, spark_sql, superset):
    """CA6, E2-9. Lote incremental con un profesional que todavía no llegó (P6, miembro inferido)."""
    carga.hasta(2)
    assert por_spark_sql(spark_sql) == redondear(TRAS_LOTE_2)
    comprobar_superset(superset("admin"), TRAS_LOTE_2)


def test_ca6_el_dashboard_muestra_el_lote_nuevo_sin_resultados_viejos(carga, superset):
    """CA6, E2-9. Con la caché de Superset llena, el lote 3 cambia el ausentismo de Norte en diciembre de 50 % a
    33,33 % (doc 04, sección 3): la tarea invalidar_cache del DAG lo hace visible sin esperar a que la caché venza.
    """
    carga.hasta(2)
    admin = superset("admin")
    for _ in range(2):  # la segunda vez ya sale de la caché
        assert round(tasa(admin, "b)", forzar=False)[("norte", "2026-12")], 2) == 50.00
    assert ultimo_lote(admin, forzar=False) == {LOTE_2}

    carga.hasta(3)
    assert round(tasa(admin, "b)", forzar=False)[("norte", "2026-12")], 2) == 33.33
    assert ultimo_lote(admin, forzar=False) == {LOTE_3}


def test_ca6_tras_el_lote_3_los_indicadores_coinciden_con_la_tabla_4_1(carga, spark_sql, superset):
    """CA6, E2-9. Estado final, con denominadores nulos (Andina) que dan "sin datos" y no 0."""
    carga.hasta(3)
    assert por_spark_sql(spark_sql) == redondear(TRAS_LOTE_3)
    comprobar_superset(superset("admin"), TRAS_LOTE_3)


def test_ca6_desglose_por_profesional_coincide_con_la_tabla_4_4(carga, superset):
    """CA6, E2-9. El desglose del dashboard, con P6 ya completo tras el lote 3."""
    carga.hasta(3)
    metricas = grafico("Indicadores por profesional")[1]["metrics"]
    filas = [
        f
        for f in datos(superset("admin"), "Indicadores por profesional")
        if f["clinica"] == "Clínica Norte"
    ]
    obtenido = {(f["mes_atencion"], f["profesional"]): tuple(f[m] for m in metricas) for f in filas}
    assert redondear(obtenido) == redondear(POR_PROFESIONAL_NORTE)


def test_ca6_un_periodo_sin_citas_da_sin_datos_y_no_cero(carga, spark_sql, superset):
    """CA6, E2-9. Enero de 2027: a) sin filas; b), c) y d) sin datos para cada clínica (doc 04, tabla 4.1)."""
    carga.hasta(3)
    enero = por_spark_sql(spark_sql, desde="2027-01", hasta="2027-01")
    assert enero == {
        (clinica, "2027-01"): ({}, None, None, None) for clinica in ("norte", "sur", "andina")
    }
    filtro = [{"col": "mes_atencion", "op": "==", "val": "2027-01"}]
    assert datos(superset("admin"), "b)", filtros=filtro) == []


def test_ca5_una_version_atrasada_no_revierte_el_estado(carga, spark_sql):
    """CA5, E2-5, E2-8. El lote 3 trae A05 en su versión 1 (RESERVADA) después de la 2 (ATENDIDA)."""
    carga.hasta(3)
    resumen = carga.ejecuciones[LOTE_3].json("transformar")
    assert (resumen["atrasados"], resumen["aplicados"]) == (
        1,
        1,
    )  # A05 descartada, A08 aplicada (tabla 4.5)
    assert spark_sql(
        f"SELECT estado, version_aplicada FROM medicitas_dw.fact_cita WHERE cita_id = '{cid('A05')}'"
    ) == [("ATENDIDA", 2)]


def test_ca3_repetir_un_lote_con_duplicados_deja_iguales_hechos_e_indicadores(
    carga, spark_sql, superset
):
    """CA3, E2-8. El lote 2 (con B05 duplicada y C01, C02 releídas en el límite del corte) otra vez, al final."""
    carga.hasta(3)
    admin = superset("admin")

    def foto():
        # "Última carga completada" no entra: su hora sí cambia, porque repetir el lote es otra publicación completa. Su
        # último lote se comprueba abajo.
        return (
            spark_sql("SELECT * FROM medicitas_dw.fact_cita ORDER BY clinica_id, cita_id"),
            por_spark_sql(spark_sql),
            {
                titulo: sorted(map(repr, datos(admin, titulo)))
                for titulo in GRAFICOS
                if not titulo.startswith("Última carga")
            },
        )

    antes = foto()
    publicado = carga.aplicar(LOTE_2).json("publicar")
    assert (publicado["aplicados"], publicado["particiones"]) == (0, [])
    assert foto() == antes

    # Ninguna cita aparece dos veces: ni el duplicado dentro del lote ni las releídas en el límite del corte.
    assert spark_sql(
        "SELECT count(*), count(DISTINCT clinica_id, cita_id) FROM medicitas_dw.fact_cita"
    ) == [(18, 18)]
    for codigo in ("B05", "C01", "C02"):
        assert spark_sql(
            f"SELECT count(*) FROM medicitas_dw.fact_cita WHERE cita_id = '{cid(codigo)}'"
        ) == [(1,)]
    assert spark_sql("SELECT count(*) FROM medicitas_dw.etl_cuarentena") == [(3,)]
    assert ultimo_lote(admin) == {
        LOTE_3
    }  # reprocesar un lote viejo no hace retroceder la última carga
