"""Dimensiones con claves sustitutas estables (SCD tipo 1) y política de dimensiones faltantes (E2-7, contrato 2).

Esperados de docs/etapa2/04-conjunto-control.md: sección 3 ("Miembro inferido": P6) y sección 4.5 (filas reales de
dim_profesional: 5, 6 y 6). Entre ejecuciones, `publicar_simulado` (conftest) hace visibles las dimensiones del staging.
"""

from datetime import date

from pyspark.sql import functions as F

from conftest import LOTE1, LOTE2, LOTE3, escribir_lote, gc, publicar_simulado
from etl import esquemas as E
from etl import rutas
from etl.transformar import transformar

# Un lote entre el 1 (25 de noviembre) y el 2 (20 de diciembre).
INTERMEDIO = "L20261201T000000Z"


def _aplicar(spark, raiz, lotes):
    t = transformar(spark, raiz, lotes)
    publicar_simulado(spark, raiz, t)
    return t


def _filas(spark, carpeta, entidad):
    """clave de negocio -> fila, de la dimensión que hay en `carpeta` (staging o visible). Comprueba de paso la
    unicidad que el contrato 2 exige: una fila por clave de negocio y una por clave sustituta."""
    filas = spark.read.schema(E.DIM[entidad]).parquet(str(carpeta)).collect()
    sk, clave = f"{entidad}_key", E.CLAVE[entidad]
    assert len({f[sk] for f in filas}) == len(filas), "clave sustituta repetida"
    assert len({f[clave] for f in filas}) == len(filas), "clave de negocio repetida"
    return {f[clave]: f for f in filas}


def _visible(spark, raiz, entidad):
    return _filas(spark, rutas.tabla(raiz, f"dim_{entidad}"), entidad)


def _claves(filas, entidad):
    return {clave: f[f"{entidad}_key"] for clave, f in filas.items()}


def test_carga_inicial(spark, control):
    t = _aplicar(spark, control, [LOTE1])
    profesionales = _visible(spark, control, "profesional")

    # Claves nuevas en orden de clave de negocio, desde 1; la -1 sin clave de negocio ni clínica.
    assert _claves(profesionales, "profesional") == {None: -1, **{gc.P[i]: i for i in range(1, 6)}}
    assert _claves(_visible(spark, control, "clinica"), "clinica") == {
        None: -1,
        gc.C1: 1,
        gc.C2: 2,
        gc.C3: 3,
    }
    assert _claves(_visible(spark, control, "servicio"), "servicio") == {
        None: -1,
        **{gc.S[i]: i for i in range(1, 6)},
    }

    desconocido = profesionales[None]
    assert (desconocido.nombre, desconocido.clinica_id, desconocido.es_inferido) == (
        E.DESCONOCIDO,
        None,
        False,
    )
    p2 = profesionales[gc.P[2]]
    assert (p2.nombre, p2.especialidad, p2.clinica_id, p2.activo) == (
        "Dra. María Jiménez",
        "Pediatría",
        gc.C1,
        True,
    )
    assert (p2.es_inferido, p2.lote_id) == (False, LOTE1)

    # 2024-01-01 a 2028-12-31: 366 + 365 + 365 + 365 + 366 días, más la fila -1.
    assert t.resumen["dimensiones"] == {
        "dim_clinica": {"filas": 4, "inferidas": 0},
        "dim_profesional": {"filas": 6, "inferidas": 0},
        "dim_servicio": {"filas": 6, "inferidas": 0},
        "dim_fecha": {"filas": 1828, "inferidas": 0},
    }


def test_miembro_inferido_que_despues_se_completa(spark, control):
    """Sección 3 del control: A10 (lote 2) referencia a P6, que no viene en profesionales.jsonl hasta el lote 3. Tras el
    lote 2, P6 es "Pendiente" e inferido; tras el lote 3 tiene su nombre, deja de ser inferido y conserva su clave.
    """
    _aplicar(spark, control, [LOTE1])
    tras_1 = _claves(_visible(spark, control, "profesional"), "profesional")

    t2 = _aplicar(spark, control, [LOTE2])
    tras_2 = _visible(spark, control, "profesional")
    p6 = tras_2[gc.P[6]]
    assert (p6.profesional_key, p6.nombre, p6.especialidad, p6.clinica_id) == (
        6,
        E.PENDIENTE,
        E.PENDIENTE,
        gc.C1,
    )
    assert (p6.activo, p6.es_inferido, p6.lote_id) == (None, True, None)
    assert t2.resumen["dimensiones"]["dim_profesional"] == {"filas": 7, "inferidas": 1}
    assert len(tras_2) - 1 == 6  # 4.5: 6 filas reales (P6 inferido)

    _aplicar(spark, control, [LOTE3])
    tras_3 = _visible(spark, control, "profesional")
    p6 = tras_3[gc.P[6]]
    assert (p6.profesional_key, p6.nombre, p6.especialidad) == (
        6,
        "Dra. Laura Méndez",
        "Medicina General",
    )
    assert (p6.activo, p6.es_inferido, p6.lote_id) == (True, False, LOTE3)
    assert len(tras_3) - 1 == 6  # 4.5: 6 filas reales (P6 completo)

    # Ninguna clave sustituta cambió en todo el recorrido.
    assert _claves(tras_3, "profesional") == {**tras_1, gc.P[6]: 6}
    assert _claves(tras_2, "profesional") == _claves(tras_3, "profesional")


def test_scd1_sobrescribe_y_conserva_lo_que_ya_no_llega(spark, control):
    """P1 cambia de especialidad: misma clave, atributo nuevo, sin historia. P2 no viene en la instantánea: se conserva
    tal cual, porque un hecho publicado puede apuntarle."""
    _aplicar(spark, control, [LOTE1])
    p1, p2, *resto = gc.PROFESIONALES
    escribir_lote(
        control, INTERMEDIO, [], profesionales=[{**p1, "especialidad": "Medicina Interna"}, *resto]
    )
    _aplicar(spark, control, [INTERMEDIO])

    profesionales = _visible(spark, control, "profesional")
    assert (
        profesionales[gc.P[1]].profesional_key,
        profesionales[gc.P[1]].especialidad,
        profesionales[gc.P[1]].lote_id,
    ) == (1, "Medicina Interna", INTERMEDIO)
    assert (
        profesionales[gc.P[2]].profesional_key,
        profesionales[gc.P[2]].nombre,
        profesionales[gc.P[2]].lote_id,
    ) == (2, "Dra. María Jiménez", LOTE1)


def test_reprocesar_un_lote_viejo_no_revierte_atributos(spark, control):
    """Reprocesar el lote 1 (por ejemplo, con `desde`/`hasta`) después del intermedio no devuelve a P1 su especialidad
    anterior: su instantánea es más vieja que la que fijó los atributos publicados."""
    _aplicar(spark, control, [LOTE1])
    p1, *resto = gc.PROFESIONALES
    escribir_lote(
        control, INTERMEDIO, [], profesionales=[{**p1, "especialidad": "Medicina Interna"}, *resto]
    )
    _aplicar(spark, control, [INTERMEDIO])
    antes = _visible(spark, control, "profesional")

    _aplicar(spark, control, [LOTE1])
    despues = _visible(spark, control, "profesional")
    assert despues[gc.P[1]].especialidad == "Medicina Interna"
    assert despues == antes


def test_repetir_un_lote_deja_las_dimensiones_iguales(spark, control):
    _aplicar(spark, control, [LOTE1, LOTE2])
    antes = {e: _visible(spark, control, e) for e in ("clinica", "profesional", "servicio")}
    t = transformar(spark, control, [LOTE2])
    for entidad, filas in antes.items():
        assert _filas(spark, t.staging / f"dim_{entidad}", entidad) == filas, entidad


def test_servicio_inferido(spark, control):
    """Un servicio referenciado que no llegó: miembro inferido con la clínica de la cita y sin duración."""
    _aplicar(spark, control, [LOTE1])
    desconocido = "05000000-0000-0000-0000-000000000099"
    cita = {
        **gc.cita("A20", gc.C1, 1, 1, "2026-12-05T15:00", "2026-12-01T15:00"),
        "servicio_id": desconocido,
    }
    escribir_lote(control, INTERMEDIO, [cita])
    t = _aplicar(spark, control, [INTERMEDIO])

    servicio = _visible(spark, control, "servicio")[desconocido]
    assert (servicio.servicio_key, servicio.nombre, servicio.clinica_id) == (6, E.PENDIENTE, gc.C1)
    assert (servicio.duracion_minutos, servicio.activo, servicio.es_inferido) == (None, None, True)
    assert t.resumen["dimensiones"]["dim_servicio"]["inferidas"] == 1


def test_una_cita_que_no_cambia_el_hecho_no_infiere(spark, control):
    """Solo infieren las citas que van a cambiar el hecho: una versión atrasada con un servicio desconocido no deja
    un miembro "Pendiente" huérfano."""
    _aplicar(spark, control, [LOTE1, LOTE2])
    a05_vieja = {
        **gc.cita("A05", gc.C1, 2, 2, "2026-12-02T16:00", "2026-11-19T12:00", origen="A04"),
        "servicio_id": "05000000-0000-0000-0000-000000000099",
    }
    escribir_lote(control, "L20261221T000000Z", [a05_vieja])
    t = transformar(spark, control, ["L20261221T000000Z"])
    assert t.resumen["dimensiones"]["dim_servicio"]["inferidas"] == 0


def test_dim_fecha(spark, control):
    t = _aplicar(spark, control, [LOTE1])
    filas = spark.read.schema(E.DIM_FECHA).parquet(str(rutas.tabla(control, "dim_fecha")))
    assert filas.count() == filas.select("fecha_key").distinct().count() == 1828

    def fecha(clave):
        return filas.where(F.col("fecha_key") == clave).first()

    # A06 cae el lunes 30 de noviembre de 2026 (hora local), semana ISO 49.
    lunes = fecha(20261130)
    assert (
        lunes.fecha,
        lunes.anio,
        lunes.trimestre,
        lunes.mes,
        lunes.nombre_mes,
        lunes.anio_mes,
    ) == (date(2026, 11, 30), 2026, 4, 11, "noviembre", "2026-11")
    assert (lunes.semana_iso, lunes.dia_semana, lunes.nombre_dia, lunes.es_fin_de_semana) == (
        49,
        1,
        "lunes",
        False,
    )
    domingo = fecha(20261129)
    assert (domingo.dia_semana, domingo.nombre_dia, domingo.es_fin_de_semana) == (
        7,
        "domingo",
        True,
    )
    no_aplica = fecha(-1)
    assert (no_aplica.fecha, no_aplica.nombre_mes, no_aplica.es_fin_de_semana) == (
        None,
        "No aplica",
        None,
    )
    assert fecha(int(E.FECHA_MIN.strftime("%Y%m%d"))) and fecha(int(E.FECHA_MAX.strftime("%Y%m%d")))

    # Ya publicada, no se vuelve a preparar.
    t2 = transformar(spark, control, [LOTE2])
    assert "dim_fecha" not in t2.resumen["dimensiones"]
    assert not (t2.staging / "dim_fecha").exists()
    assert t.resumen["dimensiones"]["dim_fecha"]["filas"] == 1828
