"""Datos de prueba del extractor contra la base real del compose.

A diferencia de las pruebas de la Etapa 1, aquí no se puede deshacer todo con un ROLLBACK: el extractor lee con su
propia conexión y solo ve lo confirmado. Por eso cada prueba crea una clínica propia, CONFIRMA sus datos y los borra al
terminar. Se conecta como superusuario (DATABASE_URL_ADMIN) para armarlos; el extractor usa su rol (DATABASE_URL).
"""

import itertools
import os
import time
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from psycopg.rows import dict_row

DSN_ADMIN = os.environ["DATABASE_URL_ADMIN"]
DSN_EXTRACTOR = os.environ["DATABASE_URL"]

# Cada cita de la prueba en una hora distinta y lejana: nunca chocan entre sí ni con la semilla (I1, I2).
_horas = itertools.count()


@pytest.fixture
def admin():
    with psycopg.connect(DSN_ADMIN, autocommit=True, row_factory=dict_row) as con:
        yield con


@pytest.fixture
def clinica(admin):
    """Una clínica con un profesional, un servicio, un paciente y una recepcionista. Se borra entera al terminar."""
    ids = {
        k: uuid.uuid4()
        for k in (
            "clinica",
            "especialidad",
            "recepcion",
            "usuario_pro",
            "profesional",
            "servicio",
            "paciente",
        )
    }
    c = ids["clinica"]
    admin.execute(
        "INSERT INTO clinica (id, nombre, identificador, zona_horaria) VALUES (%s, 'Clínica prueba', %s, "
        "'America/Costa_Rica')",
        (c, f"prueba-{c.hex[:12]}"),
    )
    admin.execute(
        "INSERT INTO especialidad (id, clinica_id, nombre) VALUES (%s, %s, 'General')",
        (ids["especialidad"], c),
    )
    admin.execute(
        "INSERT INTO usuario (id, clinica_id, rol_id, keycloak_sub, nombre) VALUES "
        "(%s, %s, 3, %s, 'Recepción prueba'), (%s, %s, 4, %s, 'Dra. Prueba')",
        (
            ids["recepcion"],
            c,
            f"sub-{ids['recepcion']}",
            ids["usuario_pro"],
            c,
            f"sub-{ids['usuario_pro']}",
        ),
    )
    admin.execute(
        "INSERT INTO profesional (id, clinica_id, usuario_id, especialidad_id, numero_colegiado) "
        "VALUES (%s, %s, %s, %s, 'COL-PRUEBA')",
        (ids["profesional"], c, ids["usuario_pro"], ids["especialidad"]),
    )
    admin.execute(
        "INSERT INTO servicio (id, clinica_id, nombre, duracion_minutos, especialidad_id) "
        "VALUES (%s, %s, 'Consulta', 30, %s)",
        (ids["servicio"], c, ids["especialidad"]),
    )
    admin.execute(
        "INSERT INTO profesional_servicio (clinica_id, profesional_id, servicio_id) VALUES (%s, %s, %s)",
        (c, ids["profesional"], ids["servicio"]),
    )
    admin.execute(
        "INSERT INTO paciente (id, clinica_id, identificacion, nombre, fecha_nacimiento) "
        "VALUES (%s, %s, '1-0000-0000', 'Paciente prueba', '1990-01-01')",
        (ids["paciente"], c),
    )
    yield ids
    for tabla in (
        "cita",
        "profesional_servicio",
        "servicio",
        "profesional",
        "paciente",
        "usuario",
        "especialidad",
    ):
        admin.execute(f"DELETE FROM {tabla} WHERE clinica_id = %s", (c,))
    admin.execute("DELETE FROM clinica WHERE id = %s", (c,))


def crear_cita(con, clinica, **columnas) -> uuid.UUID:
    """Inserta una cita RESERVADA de 30 min, en una hora que ninguna otra prueba usa. `con` decide la transacción."""
    cita_id = uuid.uuid4()
    inicio = datetime(2031, 1, 6, 14, tzinfo=timezone.utc) + timedelta(hours=next(_horas))
    valores = {
        "id": cita_id,
        "clinica_id": clinica["clinica"],
        "paciente_id": clinica["paciente"],
        "profesional_id": clinica["profesional"],
        "servicio_id": clinica["servicio"],
        "inicio": inicio,
        "fin": inicio + timedelta(minutes=30),
        "creada_por": clinica["recepcion"],
        **columnas,
    }
    con.execute(
        f"INSERT INTO cita ({', '.join(valores)}) VALUES ({', '.join(['%s'] * len(valores))})",
        list(valores.values()),
    )
    return cita_id


def cancelar(con, clinica, cita_id) -> None:
    con.execute(
        "UPDATE cita SET estado = 'CANCELADA', cancelada_por = %s, cancelada_en = now(), "
        "motivo_cancelacion = 'prueba' WHERE id = %s",
        (clinica["recepcion"], cita_id),
    )


def otro_segundo() -> None:
    """El lote_id tiene resolución de segundos: dos extracciones seguidas deben caer en segundos distintos."""
    time.sleep(1.05 - (time.time() % 1))
