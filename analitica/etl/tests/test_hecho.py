"""fact_cita: reconstruir solo las particiones afectadas, incluidas las de citas que cambian de partición (E2-8, CA3).

Los esperados salen de docs/etapa2/04-conjunto-control.md: citas por estado y anticipación de las secciones 4.1, 4.2 y
4.3, y filas del hecho de la sección 4.5, calculados a mano. Entre ejecuciones, `publicar_simulado` (conftest)
reemplaza en lo visible cada partición preparada, o la retira si quedó vacía.
"""

from collections import Counter, defaultdict

from conftest import LOTE1, LOTE2, LOTE3, escribir_lote, gc, publicar_simulado
from etl import esquemas as E
from etl import rutas
from etl.transformar import transformar

CLINICA = {gc.C1: "C1", gc.C2: "C2", gc.C3: "C3"}
BANDERAS = ("es_reservada", "es_atendida", "es_ausente", "es_cancelada", "es_reprogramada")

# Sección 4.3: tras el lote 1.
TRAS_LOTE_1 = {
    ("C1", "2026-11"): {
        "ATENDIDA": 1,
        "AUSENTE": 1,
        "CANCELADA": 1,
        "REPROGRAMADA": 1,
        "RESERVADA": 1,
    },
    ("C1", "2026-12"): {"RESERVADA": 2},
    ("C2", "2026-11"): {"ATENDIDA": 2, "AUSENTE": 1},
    ("C2", "2026-12"): {"RESERVADA": 1},
    ("C3", "2026-11"): {"REPROGRAMADA": 1},
    ("C3", "2026-12"): {"RESERVADA": 1},
}
# Sección 4.1: tras los tres lotes.
FINAL = {
    ("C1", "2026-11"): {"ATENDIDA": 2, "AUSENTE": 1, "CANCELADA": 1, "REPROGRAMADA": 1},
    ("C1", "2026-12"): {"ATENDIDA": 2, "AUSENTE": 1, "CANCELADA": 1, "RESERVADA": 1},
    ("C2", "2026-11"): {"ATENDIDA": 2, "AUSENTE": 1},
    ("C2", "2026-12"): {"ATENDIDA": 1, "CANCELADA": 1},
    ("C3", "2026-11"): {"REPROGRAMADA": 1},
    ("C3", "2026-12"): {"RESERVADA": 2},
}
# Sección 4.2: tras el lote 2 es igual al final, salvo C1 en diciembre (A08 todavía RESERVADA).
TRAS_LOTE_2 = {
    **FINAL,
    ("C1", "2026-12"): {"ATENDIDA": 1, "AUSENTE": 1, "CANCELADA": 1, "RESERVADA": 2},
}
# Sección 4.1, indicador d): anticipación promedio de las citas que no están REPROGRAMADAS.
ANTICIPACION_FINAL = {
    ("C1", "2026-11"): 96.0,
    ("C1", "2026-12"): 173.6,
    ("C2", "2026-11"): 56.0,
    ("C2", "2026-12"): 252.0,
    ("C3", "2026-11"): None,
    ("C3", "2026-12"): 199.0,
}

# Un lote entre el 1 (25 de noviembre) y el 2 (20 de diciembre).
INTERMEDIO = "L20261201T000000Z"


def _aplicar(spark, raiz, lotes):
    t = transformar(spark, raiz, lotes)
    publicar_simulado(spark, raiz, t)
    return t


def _p(mes, filas, nueva):
    return {"particion": f"anio_mes_atencion={mes}", "filas": filas, "nueva": nueva}


def _codigo(cita_id):
    """La inversa de gc.cid: ...a005 -> A05."""
    return {"a": "A", "b": "B", "c": "C", "f": "Q"}[cita_id[-4]] + f"{int(cita_id[-3:]):02d}"


def _hecho(spark, raiz):
    """código -> fila del hecho VISIBLE. Comprueba de paso las reglas del contrato 2 (sección 5) que no dependen de
    otras tablas: una fila por cita, exactamente una bandera de estado y ninguna clave nula."""
    filas = spark.read.schema(E.FACT_CITA).parquet(str(rutas.tabla(raiz, "fact_cita"))).collect()
    assert len({(f.clinica_id, f.cita_id) for f in filas}) == len(
        filas
    ), "cita repetida en el hecho"
    for f in filas:
        assert sum(f[b] for b in BANDERAS) == 1, f.cita_id
        assert None not in (
            f.clinica_key,
            f.profesional_key,
            f.servicio_key,
            f.fecha_atencion_key,
            f.fecha_creacion_key,
            f.fecha_cierre_key,
        ), f.cita_id
    return {_codigo(f.cita_id): f for f in filas}


def _por_estado(filas):
    conteo = defaultdict(Counter)
    for f in filas.values():
        conteo[(CLINICA[f.clinica_id], f.anio_mes_atencion)][f.estado] += 1
    return {clave: dict(c) for clave, c in conteo.items()}


def _anticipacion(filas):
    """Indicador d): promedio sin las REPROGRAMADAS; None ("sin datos") si no queda ninguna."""
    horas = defaultdict(list)
    for f in filas.values():
        clave = (CLINICA[f.clinica_id], f.anio_mes_atencion)
        horas[clave]  # el grupo existe aunque no tenga citas que promediar
        if f.estado != "REPROGRAMADA":
            horas[clave].append(f.anticipacion_horas)
    return {clave: round(sum(h) / len(h), 2) if h else None for clave, h in horas.items()}


def _archivos(raiz, mes):
    return sorted(
        p.name for p in (rutas.tabla(raiz, "fact_cita") / f"anio_mes_atencion={mes}").iterdir()
    )


def test_recorrido_del_conjunto_de_control(spark, control):
    """Los tres lotes en orden y el lote 2 repetido. Cada uno reescribe solo las particiones que cambia."""
    t1 = _aplicar(spark, control, [LOTE1])
    assert t1.resumen["particiones"] == [_p("2026-11", 9, True), _p("2026-12", 4, True)]
    assert _por_estado(_hecho(spark, control)) == TRAS_LOTE_1

    # Lote 2: A06 cambia noviembre; lo demás, diciembre. Las 9 de noviembre siguen ahí (conservación).
    t2 = _aplicar(spark, control, [LOTE2])
    assert t2.resumen["particiones"] == [_p("2026-11", 9, False), _p("2026-12", 9, False)]
    filas = _hecho(spark, control)
    assert len(filas) == 18  # 4.5
    assert _por_estado(filas) == TRAS_LOTE_2
    assert filas["A10"].profesional_key == 6  # P6, el miembro inferido
    assert (filas["A06"].anio_mes_atencion, filas["A06"].fecha_atencion_key) == (
        "2026-11",
        20261130,
    )
    a05 = filas["A05"]
    assert (a05.estado, a05.es_atendida, a05.version_aplicada, a05.lote_id) == (
        "ATENDIDA",
        1,
        2,
        LOTE2,
    )
    assert (a05.fecha_cierre_key, a05.anticipacion_horas, a05.duracion_minutos) == (
        20261202,
        316.0,
        30,
    )
    assert filas["A10"].fecha_cierre_key == -1
    # Reprogramaciones (sección 3): la original apunta a su sucesora; la nueva, a su origen.
    assert (filas["A04"].cita_sucesora_id, filas["A05"].cita_origen_id) == (
        gc.cid("A05"),
        gc.cid("A04"),
    )
    assert (filas["A04"].es_por_reprogramacion, filas["A05"].es_por_reprogramacion) == (0, 1)
    assert filas["C01"].cita_sucesora_id == gc.cid("C02")
    noviembre = _archivos(control, "2026-11")

    # Lote 3: solo A08 (diciembre). Noviembre ni se prepara ni se toca.
    t3 = _aplicar(spark, control, [LOTE3])
    assert t3.resumen["particiones"] == [_p("2026-12", 9, False)]
    assert not (t3.staging / "fact_cita" / "anio_mes_atencion=2026-11").exists()
    assert _archivos(control, "2026-11") == noviembre
    filas = _hecho(spark, control)
    assert _por_estado(filas) == FINAL
    assert _anticipacion(filas) == ANTICIPACION_FINAL
    assert filas["A05"].version_aplicada == 2  # la v1 atrasada no revierte

    # Lote 2 otra vez (CA3): nada que aplicar, ninguna partición que reescribir.
    t4 = transformar(spark, control, [LOTE2])
    assert t4.resumen["particiones"] == []
    assert not (t4.staging / "fact_cita").exists()


def test_cita_que_cambia_de_particion(spark, data_root):
    """E2-8: una cita que cambia de mes sale de la partición anterior y entra en la nueva. Aquí la causa es que su
    clínica cambia de zona horaria; la partición anterior queda vacía y la publicación la retira."""
    a06 = gc.cita("A06", gc.C1, 1, 1, "2026-12-01T05:30", "2026-11-24T05:30")
    a07 = gc.cita("A07", gc.C1, 1, 1, "2026-12-03T15:00", "2026-11-20T15:00")
    escribir_lote(data_root, "L20261125T000000Z", [a06, a07])
    t1 = _aplicar(spark, data_root, ["L20261125T000000Z"])
    assert t1.resumen["particiones"] == [_p("2026-11", 1, True), _p("2026-12", 1, True)]

    # En Bogotá (UTC-5), las 05:30 UTC del 1 de diciembre son las 00:30 del 1 de diciembre: A06 pasa a diciembre.
    bogota = [
        {**c, "zona_horaria": "America/Bogota"} if c["clinica_id"] == gc.C1 else c
        for c in gc.CLINICAS
    ]
    a06_v2 = gc.cita(
        "A06",
        gc.C1,
        1,
        1,
        "2026-12-01T05:30",
        "2026-11-24T05:30",
        "ATENDIDA",
        2,
        "2026-12-01T06:30",
    )
    escribir_lote(data_root, "L20261202T000000Z", [a06_v2], clinicas=bogota)
    t2 = _aplicar(spark, data_root, ["L20261202T000000Z"])

    assert t2.resumen["particiones"] == [_p("2026-11", 0, False), _p("2026-12", 2, False)]
    assert not (t2.staging / "fact_cita" / "anio_mes_atencion=2026-11").exists()
    assert not (rutas.tabla(data_root, "fact_cita") / "anio_mes_atencion=2026-11").exists()
    filas = _hecho(spark, data_root)
    assert {c: (f.estado, f.anio_mes_atencion, f.fecha_atencion_key) for c, f in filas.items()} == {
        "A06": ("ATENDIDA", "2026-12", 20261201),
        "A07": ("RESERVADA", "2026-12", 20261203),
    }


def test_la_sucesora_reescribe_la_particion_de_la_original(spark, control):
    """A21 reprograma a A07 (diciembre) y cae en enero. A07 no viene en el lote, pero su fila cambia (su sucesora), así
    que diciembre también se reescribe. En el OLTP A07 vendría en el mismo lote como REPROGRAMADA; el ETL no lo
    presupone. El resto de diciembre se copia idéntico, hasta `cargado_en`."""
    _aplicar(spark, control, [LOTE1])
    antes = _hecho(spark, control)
    a21 = gc.cita("A21", gc.C1, 1, 1, "2027-01-15T15:00", "2026-11-30T15:00", origen="A07")
    escribir_lote(control, INTERMEDIO, [a21])
    t = _aplicar(spark, control, [INTERMEDIO])

    assert t.resumen["particiones"] == [_p("2026-12", 4, False), _p("2027-01", 1, True)]
    despues = _hecho(spark, control)
    assert despues["A07"].cita_sucesora_id == gc.cid("A21")
    assert (despues["A21"].cita_origen_id, despues["A21"].es_por_reprogramacion) == (
        gc.cid("A07"),
        1,
    )
    assert despues["A07"].asDict() == {**antes["A07"].asDict(), "cita_sucesora_id": gc.cid("A21")}
    assert {c: f for c, f in despues.items() if c not in ("A07", "A21")} == {
        c: f for c, f in antes.items() if c != "A07"
    }


def test_la_original_que_llega_despues_toma_su_sucesora(spark, data_root):
    """Al revés: la sucesora ya está publicada cuando llega la original. La original la encuentra en el hecho."""
    a31 = gc.cita("A31", gc.C1, 1, 1, "2026-12-20T15:00", "2026-12-01T15:00", origen="A30")
    escribir_lote(data_root, "L20261202T000000Z", [a31])
    _aplicar(spark, data_root, ["L20261202T000000Z"])

    a30 = gc.cita(
        "A30",
        gc.C1,
        1,
        1,
        "2026-11-20T15:00",
        "2026-11-10T15:00",
        "REPROGRAMADA",
        2,
        "2026-12-01T15:00",
    )
    escribir_lote(data_root, "L20261203T000000Z", [a30])
    t = _aplicar(spark, data_root, ["L20261203T000000Z"])

    assert t.resumen["particiones"] == [_p("2026-11", 1, True)]
    filas = _hecho(spark, data_root)
    assert (filas["A30"].cita_sucesora_id, filas["A31"].cita_origen_id) == (
        gc.cid("A31"),
        gc.cid("A30"),
    )
