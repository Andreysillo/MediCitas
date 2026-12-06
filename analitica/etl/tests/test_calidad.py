"""Validación de campos, cuarentena con motivo y normalización de fechas y zonas horarias (E2-5, CA5).

Los valores esperados salen de docs/etapa2/04-conjunto-control.md (calculados a mano), no de otra consulta de Spark.
Las marcas de tiempo se comparan como texto formateado por Spark en la sesión UTC: así la prueba no depende de la zona
horaria del proceso de Python que recibe los resultados.
"""

from datetime import date

import pytest
from pyspark.sql import functions as F

from conftest import LOTE1, LOTE2, LOTE3, escribir_lote, gc, linea
from etl.calidad import preparar
from etl.esquemas import CITA_NORMALIZADA, CUARENTENA
from etl.lotes import carpeta_lotes, leer_lotes

LOTE = "L20261202T000000Z"


def _texto(df):
    """Las citas con sus marcas de tiempo como texto UTC."""
    return df.select(
        "lote_id",
        "cita_id",
        "clinica_id",
        "estado",
        "version",
        "cita_origen_id",
        "zona_horaria",
        *[
            F.date_format(c, "yyyy-MM-dd HH:mm").alias(c)
            for c in ("inicio", "creada_en", "cerrada_en")
        ],
        "fecha_atencion",
        "fecha_creacion",
        "fecha_cierre",
        "fecha_atencion_key",
        "fecha_creacion_key",
        "fecha_cierre_key",
        "anio_mes_atencion",
        "anticipacion_horas",
        "duracion_minutos",
    ).collect()


def _base(codigo, **cambios):
    """Una cita válida de C1 (Costa Rica) a la que se le cambia lo que haga falta."""
    return {**gc.cita(codigo, gc.C1, 1, 1, "2026-11-10T15:00", "2026-11-05T15:00"), **cambios}


# ---------------------------------------------------------------- conjunto de control


@pytest.fixture(scope="module")
def control_preparado(spark, tmp_path_factory):
    raiz = tmp_path_factory.mktemp("control")
    for lote in gc.LOTES:
        gc.escribir_lote(carpeta_lotes(raiz), *lote)
    lectura = leer_lotes(spark, raiz, [LOTE1, LOTE2, LOTE3])
    return raiz, lectura, preparar(lectura)


@pytest.fixture(scope="module")
def citas_control(control_preparado):
    return _texto(control_preparado[2].citas)


def test_esquemas_de_salida(control_preparado):
    _, _, p = control_preparado
    assert [(f.name, f.dataType) for f in p.citas.schema] == [
        (f.name, f.dataType) for f in CITA_NORMALIZADA
    ]
    assert [(f.name, f.dataType) for f in p.cuarentena.schema] == [
        (f.name, f.dataType) for f in CUARENTENA
    ]


def test_conteos_por_lote(control_preparado):
    """Sección 4.5: leídos, válidos y rechazados de citas.jsonl en cada lote."""
    _, lectura, p = control_preparado
    validos = {r.lote_id: r["count"] for r in p.citas.groupBy("lote_id").count().collect()}
    rechazados = {
        r.lote_id: r["count"]
        for r in p.cuarentena.where("entidad = 'cita'").groupBy("lote_id").count().collect()
    }
    assert lectura.leidos() == {LOTE1: 13, LOTE2: 15, LOTE3: 2}
    assert validos == {LOTE1: 13, LOTE2: 12, LOTE3: 2}
    assert rechazados == {LOTE2: 3}


def test_ninguna_linea_se_pierde(control_preparado):
    """Cada línea leída termina en válidas o en cuarentena (E2-5: no se descarta sin rastro)."""
    _, lectura, p = control_preparado
    salidas = {
        "cita": p.citas,
        "clinica": p.clinicas,
        "profesional": p.profesionales,
        "servicio": p.servicios,
    }
    for entidad, validas in salidas.items():
        rechazadas = p.cuarentena.where(F.col("entidad") == entidad).count()
        assert lectura.lineas[entidad].count() == validas.count() + rechazadas, entidad


def test_cuarentena_del_lote_2(control_preparado):
    """Sección 2, inválidos del lote 2: Q01, Q02 y Q03 con su motivo y la línea original intacta (CA5)."""
    raiz, _, p = control_preparado
    filas = p.cuarentena.collect()
    assert {(f.clave, f.motivo) for f in filas} == {
        (gc.cid("Q01"), "estado_desconocido"),
        (gc.cid("Q02"), "fin_antes_de_inicio"),
        (gc.cid("Q03"), "campo_obligatorio_nulo"),
    }
    en_disco = (
        (carpeta_lotes(raiz) / LOTE2 / "citas.jsonl").read_text(encoding="utf-8").splitlines()
    )
    assert sorted(f.registro for f in filas) == sorted(en_disco[-3:])
    assert {(f.lote_id, f.entidad) for f in filas} == {(LOTE2, "cita")}
    assert all(f.detectado_en is not None for f in filas)


# Sección 2 del conjunto de control: mes local (partición) y anticipación en horas de cada cita.
ESPERADO = {
    "A01": ("2026-11", 120),
    "A02": ("2026-11", 48),
    "A03": ("2026-11", 48),
    "A04": ("2026-11", 144),
    "A05": ("2026-12", 316),
    "A06": ("2026-11", 168),
    "A07": ("2026-12", 312),
    "A08": ("2026-12", 120),
    "A09": ("2026-12", 48),
    "A10": ("2026-12", 72),
    "B01": ("2026-11", 48),
    "B02": ("2026-11", 24),
    "B03": ("2026-11", 96),
    "B04": ("2026-12", 312),
    "B05": ("2026-12", 192),
    "C01": ("2026-11", 96),
    "C02": ("2026-12", 302),
    "C03": ("2026-12", 96),
}


def test_mes_local_y_anticipacion(citas_control):
    por_cita = {}
    for f in citas_control:
        por_cita.setdefault(f.cita_id, set()).add((f.anio_mes_atencion, f.anticipacion_horas))
    assert por_cita == {gc.cid(c): {(mes, float(h))} for c, (mes, h) in ESPERADO.items()}


def test_zona_horaria_cruza_el_dia_y_el_mes(citas_control):
    """A06: 05:30 UTC del 1 de diciembre es 23:30 del 30 de noviembre en Costa Rica (sección 3, 'Zona horaria')."""
    a06 = next(f for f in citas_control if f.cita_id == gc.cid("A06"))
    assert a06.inicio == "2026-12-01 05:30"  # el instante se guarda en UTC
    assert a06.zona_horaria == "America/Costa_Rica"
    assert a06.fecha_atencion == date(2026, 11, 30)
    assert a06.fecha_atencion_key == 20261130
    assert a06.anio_mes_atencion == "2026-11"


def test_cada_clinica_usa_su_propia_zona(citas_control):
    """C02 es de C3 (Bogotá, UTC-5): creada 2026-11-25 00:00 UTC = 24 de noviembre, 19:00 local."""
    c02 = next(f for f in citas_control if f.cita_id == gc.cid("C02"))
    assert c02.zona_horaria == "America/Bogota"
    assert (c02.fecha_creacion_key, c02.fecha_atencion_key) == (20261124, 20261207)


def test_fecha_de_cierre(citas_control):
    """CANCELADA cierra en cancelada_en; ATENDIDA en su última modificación; RESERVADA no cierra (-1)."""

    def de(codigo, lote):
        return next(f for f in citas_control if f.cita_id == gc.cid(codigo) and f.lote_id == lote)

    a03 = de("A03", LOTE1)
    assert (a03.cerrada_en, a03.fecha_cierre, a03.fecha_cierre_key) == (
        "2026-11-17 10:00",
        date(2026, 11, 17),
        20261117,
    )
    a01 = de("A01", LOTE1)
    assert (a01.cerrada_en, a01.fecha_cierre_key) == ("2026-11-10 16:00", 20261110)
    a05 = de("A05", LOTE1)
    assert (a05.estado, a05.cerrada_en, a05.fecha_cierre, a05.fecha_cierre_key) == (
        "RESERVADA",
        None,
        None,
        -1,
    )


@pytest.mark.parametrize("estado", ["ATENDIDA", "AUSENTE", "REPROGRAMADA"])
def test_cierre_desconocido_en_citas_anteriores_a_la_012(spark, data_root, estado):
    """Una cita cerrada con versión 1 nunca pasó por el trigger de la 012 (historia previa o semilla): su actualizada_en
    no es la fecha del desenlace, así que el cierre queda desconocido en vez de inventarse (02, sección 1).
    """
    escribir_lote(data_root, LOTE, [_base("A91", estado=estado, version=1)])
    [cita] = _texto(preparar(leer_lotes(spark, data_root, [LOTE])).citas)
    assert (cita.cerrada_en, cita.fecha_cierre, cita.fecha_cierre_key) == (None, None, -1)


def test_una_cancelada_anterior_a_la_012_si_conoce_su_cierre(spark, data_root):
    fila = _base("A92", estado="CANCELADA", version=1, cancelada_en="2026-11-08T12:00:00.000000Z")
    escribir_lote(data_root, LOTE, [fila])
    [cita] = _texto(preparar(leer_lotes(spark, data_root, [LOTE])).citas)
    assert (cita.cerrada_en, cita.fecha_cierre_key) == ("2026-11-08 12:00", 20261108)


def test_duracion_en_minutos(citas_control):
    """Sección 1: los servicios de C3 duran 60 min, los de C1 30."""
    duraciones = {(f.clinica_id, f.duracion_minutos) for f in citas_control}
    assert duraciones == {(gc.C1, 30), (gc.C2, 30), (gc.C2, 45), (gc.C3, 60)}


def test_duplicados_y_versiones_atrasadas_pasan_a_la_siguiente_etapa(citas_control):
    """Son registros válidos: resolverlos es trabajo de la deduplicación por versión, no de la validación de campos."""
    assert sum(1 for f in citas_control if f.cita_id == gc.cid("B05") and f.lote_id == LOTE2) == 2
    a05_lote3 = next(f for f in citas_control if f.cita_id == gc.cid("A05") and f.lote_id == LOTE3)
    assert (a05_lote3.estado, a05_lote3.version) == ("RESERVADA", 1)


def test_dimensiones_de_control(control_preparado):
    _, _, p = control_preparado
    assert p.cuarentena.where("entidad <> 'cita'").count() == 0
    assert (p.clinicas.count(), p.profesionales.count(), p.servicios.count()) == (9, 16, 15)


# ---------------------------------------------------------------- casos que el control no cubre

CASOS = [
    (
        "línea truncada",
        '{"cita_id": "0a000000-0000-0000-0000-00000000f010", "estado": ',
        "json_invalido",
    ),
    ("un arreglo, no un objeto", "[1, 2]", "json_invalido"),
    ("la palabra null", "null", "json_invalido"),
    ("fecha sin T ni Z", _base("Q12", inicio="2026-11-10 15:00:00"), "formato_invalido"),
    ("fecha sin microsegundos", _base("Q13", creada_en="2026-11-05T15:00:00Z"), "formato_invalido"),
    ("version como texto", _base("Q14", version="2"), "formato_invalido"),
    ("version decimal", _base("Q15", version=2.5), "formato_invalido"),
    (
        "sin la clave estado",
        {k: v for k, v in _base("Q16").items() if k != "estado"},
        "campo_obligatorio_nulo",
    ),
    ("profesional en blanco", _base("Q17", profesional_id="   "), "campo_obligatorio_nulo"),
    ("servicio que no es UUID", _base("Q18", servicio_id="consulta-1"), "uuid_invalido"),
    ("estado desconocido", _base("Q19", estado="EN_ESPERA"), "estado_desconocido"),
    ("version cero", _base("Q20", version=0), "version_invalida"),
    ("fin igual a inicio", _base("Q21", fin="2026-11-10T15:00:00.000000Z"), "fin_antes_de_inicio"),
    ("CANCELADA sin cancelada_en", _base("Q22", estado="CANCELADA"), "cancelacion_inconsistente"),
    (
        "ATENDIDA con cancelada_en",
        _base("Q23", estado="ATENDIDA", version=2, cancelada_en="2026-11-10T16:00:00.000000Z"),
        "cancelacion_inconsistente",
    ),
    (
        "se reprograma a sí misma",
        _base("Q24", cita_origen_id=gc.cid("Q24")),
        "cita_origen_invalida",
    ),
    (
        "clínica que no vino en el lote",
        _base("Q25", clinica_id="0c000000-0000-0000-0000-000000000099"),
        "zona_horaria_desconocida",
    ),
    (
        "atención en 2030",
        _base("Q26", inicio="2030-01-10T15:00:00.000000Z", fin="2030-01-10T15:30:00.000000Z"),
        "fecha_fuera_de_rango",
    ),
    (
        "dos problemas: gana el primero de MOTIVOS",
        _base("Q27", estado="EN_ESPERA", clinica_id=None),
        "campo_obligatorio_nulo",
    ),
]


@pytest.fixture(scope="module")
def casos_preparados(spark, tmp_path_factory):
    raiz = tmp_path_factory.mktemp("casos")
    valida = _base("A01")
    escribir_lote(raiz, LOTE, [valida] + [fila for _, fila, _ in CASOS])
    p = preparar(leer_lotes(spark, raiz, [LOTE]))
    return {f.registro: f.motivo for f in p.cuarentena.collect()}, p.citas.select(
        "cita_id"
    ).collect()


@pytest.mark.parametrize("descripcion, fila, motivo", CASOS, ids=[c[0] for c in CASOS])
def test_motivo_de_cuarentena(casos_preparados, descripcion, fila, motivo):
    motivos, _ = casos_preparados
    assert motivos[linea(fila)] == motivo


def test_solo_la_cita_valida_pasa(casos_preparados):
    motivos, validas = casos_preparados
    assert [f.cita_id for f in validas] == [gc.cid("A01")]
    assert len(motivos) == len(CASOS)


def test_normalizacion_de_texto(spark, data_root):
    """UUID en mayúscula y con espacios, estado en minúscula, texto vacío: se normalizan en vez de rechazarse."""
    fila = _base(
        "A90",
        estado=" atendida ",
        version=2,
        actualizada_en="2026-11-10T16:00:00.000000Z",
        cita_origen_id="",
    )
    fila["cita_id"] = fila["cita_id"].upper()
    fila["clinica_id"] = f"  {gc.C1.upper()} "
    escribir_lote(data_root, LOTE, [fila])
    p = preparar(leer_lotes(spark, data_root, [LOTE]))
    assert p.cuarentena.count() == 0
    [cita] = _texto(p.citas)
    assert (cita.cita_id, cita.clinica_id, cita.estado) == (gc.cid("A90"), gc.C1, "ATENDIDA")
    assert cita.cita_origen_id is None
    assert (cita.cerrada_en, cita.fecha_cierre_key) == ("2026-11-10 16:00", 20261110)


def test_el_mismo_instante_cae_en_meses_distintos_segun_la_clinica(spark, data_root):
    """2026-12-01 05:30 UTC: 23:30 del 30 de noviembre en Costa Rica (UTC-6), 00:30 del 1 de diciembre en Bogotá
    (UTC-5). La zona sale de la clínica de cada cita, no de una zona fija."""
    instante = {"inicio": "2026-12-01T05:30:00.000000Z", "fin": "2026-12-01T06:30:00.000000Z"}
    costa_rica = {**gc.cita("A91", gc.C1, 1, 1, "2026-12-01T05:30", "2026-11-20T15:00"), **instante}
    bogota = {**gc.cita("C91", gc.C3, 5, 5, "2026-12-01T05:30", "2026-11-20T15:00"), **instante}
    escribir_lote(data_root, LOTE, [costa_rica, bogota])
    citas = {f.cita_id: f for f in _texto(preparar(leer_lotes(spark, data_root, [LOTE])).citas)}
    assert (citas[gc.cid("A91")].fecha_atencion_key, citas[gc.cid("A91")].anio_mes_atencion) == (
        20261130,
        "2026-11",
    )
    assert (citas[gc.cid("C91")].fecha_atencion_key, citas[gc.cid("C91")].anio_mes_atencion) == (
        20261201,
        "2026-12",
    )


def test_dimensiones_invalidas(spark, data_root):
    """Una clínica con zona inválida va a cuarentena, y sus citas también: sin zona no hay hora local."""
    c1, c2, c3 = gc.CLINICAS
    clinicas = [c1, {**c2, "zona_horaria": "Costa Rica/San José"}, c3]
    p1, p2, p3, *resto = gc.PROFESIONALES
    profesionales = [p1, {**p2, "activo": "si"}, {**p3, "nombre": "  "}, *resto]
    s1, *otros = gc.SERVICIOS
    servicios = [{**s1, "duracion_minutos": 0}, *otros]
    en_c1 = _base("A01")
    en_c2 = gc.cita("B01", gc.C2, 3, 3, "2026-11-11T14:00", "2026-11-09T14:00")
    escribir_lote(data_root, LOTE, [en_c1, en_c2], clinicas, profesionales, servicios)

    p = preparar(leer_lotes(spark, data_root, [LOTE]))
    rechazos = {(f.entidad, f.clave, f.motivo) for f in p.cuarentena.collect()}
    assert rechazos == {
        ("clinica", gc.C2, "zona_horaria_invalida"),
        ("profesional", gc.P[2], "formato_invalido"),
        ("profesional", gc.P[3], "campo_obligatorio_nulo"),
        ("servicio", gc.S[1], "duracion_invalida"),
        ("cita", gc.cid("B01"), "zona_horaria_desconocida"),
    }
    # La cita de C1 sigue siendo válida aunque su servicio se rechazó: las referencias faltantes se resuelven al armar
    # el hecho (miembro inferido), no aquí.
    assert [f.cita_id for f in p.citas.collect()] == [gc.cid("A01")]
    assert sorted(f.clinica_id for f in p.clinicas.collect()) == [gc.C1, gc.C3]


def test_la_zona_vigente_es_la_del_lote_mas_reciente(spark, data_root):
    """Si dos lotes traen zonas distintas para la misma clínica, todas las citas usan la del corte más reciente."""
    viejo, nuevo = "L20261201T000000Z", "L20261202T000000Z"
    c1, *resto = gc.CLINICAS
    a06 = gc.cita("A06", gc.C1, 1, 1, "2026-12-01T05:30", "2026-11-24T05:30")
    escribir_lote(data_root, viejo, [a06], [{**c1, "zona_horaria": "America/Bogota"}, *resto])
    escribir_lote(data_root, nuevo, [], [c1, *resto])
    [cita] = _texto(preparar(leer_lotes(spark, data_root, [viejo, nuevo])).citas)
    assert (cita.lote_id, cita.zona_horaria, cita.anio_mes_atencion) == (
        viejo,
        "America/Costa_Rica",
        "2026-11",
    )
