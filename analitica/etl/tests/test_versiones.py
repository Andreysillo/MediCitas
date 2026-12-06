"""Cuarentena con motivo y deduplicación por versión entre ejecuciones (E2-5, E2-8, CA3, CA5).

Los conteos esperados salen de docs/etapa2/04-conjunto-control.md (sección 4.5) y del estado final de cada cita
(sección 2), calculados a mano. Entre ejecuciones, la publicación se reemplaza por `publicar_simulado` (conftest), que
intercambia las particiones preparadas: lo que se prueba aquí es qué cambios produce la transformación.
"""

import json

import pytest

from conftest import LOTE1, LOTE2, LOTE3, gc, leer_hecho_simulado, publicar_simulado
from etl import esquemas as E
from etl import rutas
from etl.calidad import preparar
from etl.lotes import leer_lotes
from etl.transformar import transformar
from etl.versiones import vigentes

CODIGOS = [
    "A01",
    "A02",
    "A03",
    "A04",
    "A05",
    "A06",
    "A07",
    "A08",
    "A09",
    "A10",
    "B01",
    "B02",
    "B03",
    "B04",
    "B05",
    "C01",
    "C02",
    "C03",
]
CODIGO = {gc.cid(c): c for c in CODIGOS + ["Q01", "Q02", "Q03"]}

# Sección 2 del conjunto de control: estado final y versión de cada cita tras los tres lotes.
FINAL = {
    "A01": ("ATENDIDA", 2),
    "A02": ("AUSENTE", 2),
    "A03": ("CANCELADA", 2),
    "A04": ("REPROGRAMADA", 2),
    "A05": ("ATENDIDA", 2),
    "A06": ("ATENDIDA", 2),
    "A07": ("CANCELADA", 2),
    "A08": ("ATENDIDA", 2),
    "A09": ("AUSENTE", 2),
    "A10": ("RESERVADA", 1),
    "B01": ("ATENDIDA", 2),
    "B02": ("ATENDIDA", 2),
    "B03": ("AUSENTE", 2),
    "B04": ("CANCELADA", 2),
    "B05": ("ATENDIDA", 2),
    "C01": ("REPROGRAMADA", 2),
    "C02": ("RESERVADA", 1),
    "C03": ("RESERVADA", 1),
}


def _conteos(t, lote):
    m = t.resumen["por_lote"][lote]
    return {
        k: m[k] for k in ("leidos", "validos", "rechazados", "aplicados", "repetidos", "atrasados")
    }


def _clasificacion(t):
    """(lote, código, clasificación) de cada cita válida."""
    return sorted(
        (f.lote_id, CODIGO[f.cita_id], f.clasificacion)
        for f in t.clasificadas.select("lote_id", "cita_id", "clasificacion").collect()
    )


def _cambios(t):
    """código -> (estado, versión, anio_mes_anterior) de lo que cambia el hecho."""
    filas = t.cambios.select("cita_id", "estado", "version", "anio_mes_anterior").collect()
    assert len(filas) == len(
        {f.cita_id for f in filas}
    ), "una cita aparece dos veces en los cambios"
    return {CODIGO[f.cita_id]: (f.estado, f.version, f.anio_mes_anterior) for f in filas}


def _cuarentena_preparada(spark, t):
    filas = spark.read.schema(E.CUARENTENA).parquet(str(t.staging / "etl_cuarentena")).collect()
    return sorted((f.lote_id, CODIGO.get(f.clave, f.clave), f.motivo) for f in filas)


@pytest.fixture
def tras_lote_1(spark, control):
    publicar_simulado(spark, control, transformar(spark, control, [LOTE1]))
    return control


@pytest.fixture
def tras_lote_2(spark, tras_lote_1):
    publicar_simulado(spark, tras_lote_1, transformar(spark, tras_lote_1, [LOTE2]))
    return tras_lote_1


# ---------------------------------------------------------------- deduplicación


def test_carga_inicial_sobre_warehouse_vacio(spark, control):
    t = transformar(spark, control, [LOTE1])
    assert _conteos(t, LOTE1) == {
        "leidos": 13,
        "validos": 13,
        "rechazados": 0,
        "aplicados": 13,
        "repetidos": 0,
        "atrasados": 0,
    }
    assert all(anterior is None for _, _, anterior in _cambios(t).values())


def test_lote_2_tras_el_1(spark, tras_lote_1):
    """Sección 4.5: 15 leídos, 12 válidos, 3 rechazados y 9 aplicados. B05 viene dos veces; C01 y C02 son relecturas
    del corte con la misma versión que ya está aplicada."""
    t = transformar(spark, tras_lote_1, [LOTE2])
    assert _conteos(t, LOTE2) == {
        "leidos": 15,
        "validos": 12,
        "rechazados": 3,
        "aplicados": 9,
        "repetidos": 3,
        "atrasados": 0,
    }
    assert [c for _, c, clase in _clasificacion(t) if clase == E.REPETIDA] == ["B05", "C01", "C02"]

    cambios = _cambios(t)
    assert sorted(cambios) == ["A05", "A06", "A07", "A08", "A09", "A10", "B04", "B05", "C03"]
    # Las que ya estaban en el hecho traen su partición anterior (E2-8: se reconstruye también esa); las nuevas no.
    assert cambios["A05"] == ("ATENDIDA", 2, "2026-12")
    assert cambios["A06"] == ("ATENDIDA", 2, "2026-11")
    assert cambios["B04"] == ("CANCELADA", 2, "2026-12")
    assert cambios["A08"] == ("RESERVADA", 1, None)


def test_version_atrasada_no_revierte(spark, tras_lote_2):
    """CA5: el lote 3 trae A05 v1 después de que se aplicó v2. Se clasifica ATRASADA y A05 sigue ATENDIDA v2."""
    t = transformar(spark, tras_lote_2, [LOTE3])
    assert _conteos(t, LOTE3) == {
        "leidos": 2,
        "validos": 2,
        "rechazados": 0,
        "aplicados": 1,
        "repetidos": 0,
        "atrasados": 1,
    }
    assert _clasificacion(t) == [(LOTE3, "A05", E.ATRASADA), (LOTE3, "A08", E.APLICADA)]
    assert _cambios(t) == {"A08": ("ATENDIDA", 2, "2026-12")}

    publicar_simulado(spark, tras_lote_2, t)
    hecho = leer_hecho_simulado(spark, tras_lote_2)
    assert (gc.cid("A05"), "ATENDIDA", 2) in hecho
    assert {CODIGO[c]: (estado, v) for c, estado, v in hecho} == FINAL


def test_repetir_un_lote_no_cambia_nada(spark, tras_lote_2):
    """CA3: aplicar el lote 2 por segunda vez da 0 aplicados, el hecho queda idéntico y la cuarentena sigue con 3."""
    antes = leer_hecho_simulado(spark, tras_lote_2)
    t = transformar(spark, tras_lote_2, [LOTE2])
    assert _conteos(t, LOTE2) == {
        "leidos": 15,
        "validos": 12,
        "rechazados": 3,
        "aplicados": 0,
        "repetidos": 12,
        "atrasados": 0,
    }
    assert t.cambios.count() == 0
    assert len(_cuarentena_preparada(spark, t)) == 3

    publicar_simulado(spark, tras_lote_2, t)
    assert leer_hecho_simulado(spark, tras_lote_2) == antes
    assert len(antes) == 18


def test_varios_lotes_juntos_equivalen_a_aplicarlos_en_orden(spark, tras_lote_2, tmp_path_factory):
    """06-dag.md, sección 2: con varios lotes en una ejecución gana la versión mayor de cada cita, igual que si se
    aplicaran uno por uno. Los tres lotes juntos sobre un warehouse vacío dan el estado final de la sección 2.
    """
    raiz = tmp_path_factory.mktemp("juntos")
    for lote in gc.LOTES:
        gc.escribir_lote(raiz / "crudo" / "lotes", *lote)
    t = transformar(spark, raiz, [LOTE1, LOTE2, LOTE3])

    assert {c: (estado, v) for c, (estado, v, _) in _cambios(t).items()} == FINAL
    # El lote que gana cada cita se lleva el "aplicado"; las copias viejas o repetidas de los otros lotes no.
    assert {lote: _conteos(t, lote) for lote in (LOTE1, LOTE2, LOTE3)} == {
        LOTE1: {
            "leidos": 13,
            "validos": 13,
            "rechazados": 0,
            "aplicados": 7,
            "repetidos": 2,
            "atrasados": 4,
        },
        LOTE2: {
            "leidos": 15,
            "validos": 12,
            "rechazados": 3,
            "aplicados": 10,
            "repetidos": 1,
            "atrasados": 1,
        },
        LOTE3: {
            "leidos": 2,
            "validos": 2,
            "rechazados": 0,
            "aplicados": 1,
            "repetidos": 0,
            "atrasados": 1,
        },
    }

    # Y coincide con aplicar 1, 2 y 3 en orden.
    publicar_simulado(spark, tras_lote_2, transformar(spark, tras_lote_2, [LOTE3]))
    publicar_simulado(spark, raiz, t)
    assert leer_hecho_simulado(spark, raiz) == leer_hecho_simulado(spark, tras_lote_2)


def test_version_atrasada_dentro_de_la_misma_ejecucion(spark, tras_lote_1):
    """Lotes 2 y 3 juntos: A05 llega en v2 (lote 2) y en v1 (lote 3, más reciente). Gana la versión, no el lote."""
    t = transformar(spark, tras_lote_1, [LOTE2, LOTE3])
    assert _cambios(t)["A05"] == ("ATENDIDA", 2, "2026-12")
    assert (LOTE3, "A05", E.ATRASADA) in _clasificacion(t)


def test_misma_version_con_contenido_distinto_se_desempata_igual_en_cualquier_orden(
    spark, tmp_path_factory
):
    """Dos copias de la misma cita, misma versión, mismo lote, distinto contenido: el OLTP nunca las produce, pero si
    llegan, la ganadora no puede depender del orden de las líneas en el archivo (decisión 5)."""
    from conftest import escribir_lote

    lote = "L20261202T000000Z"
    a = {
        **gc.cita("A93", gc.C1, 1, 1, "2026-11-10T15:00", "2026-11-05T15:00"),
        "estado": "ATENDIDA",
        "version": 2,
        "actualizada_en": "2026-11-10T16:00:00.000000Z",
    }
    b = {**a, "estado": "AUSENTE"}
    ganadoras = set()
    for orden in ([a, b], [b, a]):
        raiz = tmp_path_factory.mktemp("desempate")
        escribir_lote(raiz, lote, orden)
        t = transformar(spark, raiz, [lote])
        [ganadora] = t.cambios.select("estado").collect()
        ganadoras.add(ganadora.estado)
    assert len(ganadoras) == 1


# ---------------------------------------------------------------- cuarentena


def test_cuarentena_con_motivo(spark, tras_lote_1):
    t = transformar(spark, tras_lote_1, [LOTE2])
    assert _cuarentena_preparada(spark, t) == [
        (LOTE2, "Q01", "estado_desconocido"),
        (LOTE2, "Q02", "fin_antes_de_inicio"),
        (LOTE2, "Q03", "campo_obligatorio_nulo"),
    ]


def test_la_cuarentena_conserva_los_rechazos_de_otros_lotes(spark, tras_lote_2):
    """Procesar el lote 3 reconstruye la cuarentena completa: los rechazos del lote 2 siguen ahí, una sola vez."""
    t = transformar(spark, tras_lote_2, [LOTE3])
    assert [motivo for lote, _, motivo in _cuarentena_preparada(spark, t) if lote == LOTE2] == [
        "estado_desconocido",
        "fin_antes_de_inicio",
        "campo_obligatorio_nulo",
    ]
    assert len(_cuarentena_preparada(spark, t)) == 3


def test_la_cuarentena_no_es_visible_hasta_publicar(spark, tras_lote_1):
    t = transformar(spark, tras_lote_1, [LOTE2])
    visible = spark.read.schema(E.CUARENTENA).parquet(
        str(rutas.tabla(tras_lote_1, "etl_cuarentena"))
    )
    assert visible.count() == 0
    assert len(_cuarentena_preparada(spark, t)) == 3


# ---------------------------------------------------------------- la fase como un todo


def test_metricas_en_el_staging(spark, tras_lote_1):
    t = transformar(spark, tras_lote_1, [LOTE2])
    guardadas = json.loads((t.staging / "metricas.json").read_text(encoding="utf-8"))
    assert guardadas == t.resumen
    assert t.staging == rutas.staging(tras_lote_1, LOTE2)
    assert (
        t.resumen["leidos"],
        t.resumen["validos"],
        t.resumen["rechazados"],
        t.resumen["aplicados"],
    ) == (15, 12, 3, 9)


def test_descarta_el_staging_de_intentos_anteriores(spark, control):
    """Reintento de Airflow: lo que dejó un intento anterior (de este u otro conjunto de lotes) no se mezcla."""
    viejo = rutas.staging(control, "L20200101T000000Z")
    viejo.mkdir(parents=True)
    (viejo / "basura.parquet").write_bytes(b"no es parquet")
    t = transformar(spark, control, [LOTE1])
    assert not viejo.exists()
    assert sorted(p.name for p in rutas.staging_raiz(control).iterdir()) == [LOTE1]
    assert t.resumen["aplicados"] == 13


def test_no_transforma_con_una_publicacion_en_curso(spark, control):
    rutas.diario(control).parent.mkdir(parents=True)
    rutas.diario(control).write_text("{}", encoding="utf-8")
    with pytest.raises(RuntimeError, match="recuperar"):
        transformar(spark, control, [LOTE1])


def test_sin_lotes_no_hace_nada(spark, control):
    t = transformar(spark, control, [])
    assert t.resumen["lotes"] == [] and t.resumen["aplicados"] == 0
    assert not rutas.staging_raiz(control).exists()


# ---------------------------------------------------------------- dimensiones


def test_dimension_vigente_es_la_del_lote_mas_reciente(spark, control):
    """P6 solo llega en el lote 3; los demás profesionales vienen en los tres lotes y quedan una vez, con el lote 3."""
    p = preparar(leer_lotes(spark, control, [LOTE1, LOTE2, LOTE3]))
    filas = vigentes(p.profesionales, "profesional_id").collect()
    assert sorted(f.profesional_id for f in filas) == sorted(gc.P.values())
    assert {f.lote_id for f in filas} == {LOTE3}
