"""Genera el conjunto de control de la Etapa 2: tres lotes crudos que siguen el contrato 1.

Uso:  python generar_control.py [carpeta_destino]     (por defecto ./lotes)

Los datos están escritos a mano, fila por fila, para que los resultados esperados de
docs/etapa2/04-conjunto-control.md se puedan verificar sin ejecutar nada. Este script solo los
serializa y calcula los conteos y SHA-256 del manifiesto. Ejecutarlo dos veces produce los mismos bytes.
"""

import hashlib
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

ESQUEMA_VERSION = 1

# ---------- identificadores (UUID legibles: el prefijo dice qué es) ----------
C1, C2, C3 = (f"0c000000-0000-0000-0000-00000000000{i}" for i in (1, 2, 3))
P = {i: f"0b000000-0000-0000-0000-00000000000{i}" for i in range(1, 7)}
S = {i: f"05000000-0000-0000-0000-00000000000{i}" for i in range(1, 6)}


def cid(codigo):
    """A01 -> 0a000000-...-00000000a001, B05 -> ...b005, Q2 -> ...f002."""
    letra = {"A": "a", "B": "b", "C": "c", "Q": "f"}[codigo[0]]
    return f"0a000000-0000-0000-0000-00000000{letra}{int(codigo[1:]):03d}"


CLINICAS = [
    {
        "clinica_id": C1,
        "nombre": "Clínica Norte",
        "identificador": "norte",
        "zona_horaria": "America/Costa_Rica",
    },
    {
        "clinica_id": C2,
        "nombre": "Clínica Sur",
        "identificador": "sur",
        "zona_horaria": "America/Costa_Rica",
    },
    {
        "clinica_id": C3,
        "nombre": "Clínica Andina",
        "identificador": "andina",
        "zona_horaria": "America/Bogota",
    },
]

PROFESIONALES = [
    {
        "profesional_id": P[1],
        "clinica_id": C1,
        "nombre": "Dr. Andrés Solano",
        "especialidad": "Medicina General",
        "activo": True,
    },
    {
        "profesional_id": P[2],
        "clinica_id": C1,
        "nombre": "Dra. María Jiménez",
        "especialidad": "Pediatría",
        "activo": True,
    },
    {
        "profesional_id": P[3],
        "clinica_id": C2,
        "nombre": "Dr. Carlos Rojas",
        "especialidad": "Medicina General",
        "activo": True,
    },
    {
        "profesional_id": P[4],
        "clinica_id": C2,
        "nombre": "Dra. Sofía Vargas",
        "especialidad": "Dermatología",
        "activo": True,
    },
    {
        "profesional_id": P[5],
        "clinica_id": C3,
        "nombre": "Dr. Julián Torres",
        "especialidad": "Odontología",
        "activo": True,
    },
]
P6 = {
    "profesional_id": P[6],
    "clinica_id": C1,
    "nombre": "Dra. Laura Méndez",
    "especialidad": "Medicina General",
    "activo": True,
}

SERVICIOS = [
    {
        "servicio_id": S[1],
        "clinica_id": C1,
        "nombre": "Consulta general",
        "especialidad": "Medicina General",
        "duracion_minutos": 30,
        "activo": True,
    },
    {
        "servicio_id": S[2],
        "clinica_id": C1,
        "nombre": "Control pediátrico",
        "especialidad": "Pediatría",
        "duracion_minutos": 30,
        "activo": True,
    },
    {
        "servicio_id": S[3],
        "clinica_id": C2,
        "nombre": "Consulta general",
        "especialidad": "Medicina General",
        "duracion_minutos": 30,
        "activo": True,
    },
    {
        "servicio_id": S[4],
        "clinica_id": C2,
        "nombre": "Consulta dermatológica",
        "especialidad": "Dermatología",
        "duracion_minutos": 45,
        "activo": True,
    },
    {
        "servicio_id": S[5],
        "clinica_id": C3,
        "nombre": "Limpieza dental",
        "especialidad": "Odontología",
        "duracion_minutos": 60,
        "activo": True,
    },
]
DURACION = {s["servicio_id"]: s["duracion_minutos"] for s in SERVICIOS}


def ts(texto):
    return datetime.strptime(texto, "%Y-%m-%dT%H:%M")


def iso(dt):
    return None if dt is None else dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def cita(
    codigo,
    clinica,
    prof,
    serv,
    inicio,
    creada,
    estado="RESERVADA",
    version=1,
    actualizada=None,
    origen=None,
    fin=None,
):
    """Una línea de citas.jsonl. Fechas en UTC, 'YYYY-MM-DDTHH:MM'."""
    ini = ts(inicio)
    act = ts(actualizada) if actualizada else ts(creada)
    return {
        "cita_id": cid(codigo),
        "clinica_id": clinica,
        "profesional_id": P[prof],
        "servicio_id": S[serv],
        "estado": estado,
        "inicio": iso(ini),
        "fin": iso(ts(fin) if fin else ini + timedelta(minutes=DURACION[S[serv]])),
        "creada_en": iso(ts(creada)),
        "cancelada_en": iso(act) if estado == "CANCELADA" else None,
        "actualizada_en": iso(act),
        "cita_origen_id": cid(origen) if origen else None,
        "version": version,
    }


# ---------- Lote 1: carga inicial, corte 2026-11-25T00:00Z ----------
LOTE1 = [
    cita(
        "A01", C1, 1, 1, "2026-11-10T15:00", "2026-11-05T15:00", "ATENDIDA", 2, "2026-11-10T16:00"
    ),
    cita("A02", C1, 1, 1, "2026-11-12T15:00", "2026-11-10T15:00", "AUSENTE", 2, "2026-11-12T16:00"),
    cita(
        "A03", C1, 2, 2, "2026-11-18T16:00", "2026-11-16T16:00", "CANCELADA", 2, "2026-11-17T10:00"
    ),
    cita(
        "A04",
        C1,
        2,
        2,
        "2026-11-20T16:00",
        "2026-11-14T16:00",
        "REPROGRAMADA",
        2,
        "2026-11-19T12:00",
    ),
    cita("A05", C1, 2, 2, "2026-12-02T16:00", "2026-11-19T12:00", origen="A04"),
    # 23:30 del 30 de noviembre en Costa Rica = 05:30 UTC del 1 de diciembre: pertenece a noviembre.
    cita("A06", C1, 1, 1, "2026-12-01T05:30", "2026-11-24T05:30"),
    cita("A07", C1, 1, 1, "2026-12-03T15:00", "2026-11-20T15:00"),
    cita(
        "B01", C2, 3, 3, "2026-11-11T14:00", "2026-11-09T14:00", "ATENDIDA", 2, "2026-11-11T15:00"
    ),
    cita(
        "B02", C2, 3, 3, "2026-11-13T14:00", "2026-11-12T14:00", "ATENDIDA", 2, "2026-11-13T15:00"
    ),
    cita("B03", C2, 4, 4, "2026-11-19T15:00", "2026-11-15T15:00", "AUSENTE", 2, "2026-11-19T16:00"),
    cita("B04", C2, 4, 4, "2026-12-04T15:00", "2026-11-21T15:00"),
    # C01 y C02 cambian justo en el corte: entran en este lote y se releen en el siguiente (límite inclusivo).
    cita(
        "C01",
        C3,
        5,
        5,
        "2026-11-27T14:00",
        "2026-11-23T14:00",
        "REPROGRAMADA",
        2,
        "2026-11-25T00:00",
    ),
    cita("C02", C3, 5, 5, "2026-12-07T14:00", "2026-11-25T00:00", origen="C01"),
]

# ---------- Lote 2: incremental, ventana [2026-11-25T00:00Z, 2026-12-20T00:00Z] ----------
B05 = cita(
    "B05", C2, 3, 3, "2026-12-09T14:00", "2026-12-01T14:00", "ATENDIDA", 2, "2026-12-09T15:00"
)
LOTE2 = [
    cita(
        "A05",
        C1,
        2,
        2,
        "2026-12-02T16:00",
        "2026-11-19T12:00",
        "ATENDIDA",
        2,
        "2026-12-02T17:00",
        origen="A04",
    ),
    cita(
        "A06", C1, 1, 1, "2026-12-01T05:30", "2026-11-24T05:30", "ATENDIDA", 2, "2026-12-01T06:30"
    ),
    cita(
        "A07", C1, 1, 1, "2026-12-03T15:00", "2026-11-20T15:00", "CANCELADA", 2, "2026-12-01T10:00"
    ),
    cita("A08", C1, 2, 2, "2026-12-10T16:00", "2026-12-05T16:00"),
    cita("A09", C1, 1, 1, "2026-12-11T15:00", "2026-12-09T15:00", "AUSENTE", 2, "2026-12-11T16:00"),
    # P6 no viene en profesionales.jsonl de este lote: el ETL debe crear un miembro inferido.
    cita("A10", C1, 6, 1, "2026-12-15T15:00", "2026-12-12T15:00"),
    cita(
        "B04", C2, 4, 4, "2026-12-04T15:00", "2026-11-21T15:00", "CANCELADA", 2, "2026-12-02T09:00"
    ),
    B05,
    dict(B05),  # duplicado exacto dentro del lote
    cita(
        "C01",
        C3,
        5,
        5,
        "2026-11-27T14:00",
        "2026-11-23T14:00",
        "REPROGRAMADA",
        2,
        "2026-11-25T00:00",
    ),
    cita("C02", C3, 5, 5, "2026-12-07T14:00", "2026-11-25T00:00", origen="C01"),
    cita("C03", C3, 5, 5, "2026-12-14T14:00", "2026-12-10T14:00"),
    # Inválidos: deben terminar en cuarentena con su motivo.
    cita("Q01", C1, 1, 1, "2026-12-16T15:00", "2026-12-15T12:00", "CONFIRMADA"),
    cita("Q02", C1, 1, 1, "2026-12-17T15:00", "2026-12-15T12:00", fin="2026-12-17T14:30"),
    {**cita("Q03", C1, 1, 1, "2026-12-18T15:00", "2026-12-15T12:00"), "clinica_id": None},
]

# ---------- Lote 3: incremental, ventana [2026-12-20T00:00Z, 2026-12-22T00:00Z] ----------
LOTE3 = [
    # Versión atrasada inyectada a mano (la extracción real nunca la produciría): no debe revertir A05.
    cita("A05", C1, 2, 2, "2026-12-02T16:00", "2026-11-19T12:00", origen="A04"),
    cita(
        "A08", C1, 2, 2, "2026-12-10T16:00", "2026-12-05T16:00", "ATENDIDA", 2, "2026-12-21T10:00"
    ),
]

LOTES = [
    ("L20261125T000000Z", "INICIAL", None, "2026-11-25T00:00", LOTE1, PROFESIONALES),
    (
        "L20261220T000000Z",
        "INCREMENTAL",
        "2026-11-25T00:00",
        "2026-12-20T00:00",
        LOTE2,
        PROFESIONALES,
    ),
    (
        "L20261222T000000Z",
        "INCREMENTAL",
        "2026-12-20T00:00",
        "2026-12-22T00:00",
        LOTE3,
        PROFESIONALES + [P6],
    ),
]


def escribir_lote(destino, lote_id, tipo, desde, corte, citas, profesionales):
    carpeta = destino / lote_id
    carpeta.mkdir(parents=True, exist_ok=True)
    archivos = []
    for nombre, filas in (
        ("citas.jsonl", citas),
        ("clinicas.jsonl", CLINICAS),
        ("profesionales.jsonl", profesionales),
        ("servicios.jsonl", SERVICIOS),
    ):
        contenido = "".join(json.dumps(f, ensure_ascii=False) + "\n" for f in filas).encode("utf-8")
        (carpeta / nombre).write_bytes(contenido)
        archivos.append(
            {
                "nombre": nombre,
                "registros": len(filas),
                "sha256": hashlib.sha256(contenido).hexdigest(),
            }
        )
    manifiesto = {
        "lote_id": lote_id,
        "esquema_version": ESQUEMA_VERSION,
        "tipo": tipo,
        "ventana": {"desde": iso(ts(desde)) if desde else None, "corte": iso(ts(corte))},
        "extraido_en": iso(ts(corte)),
        "archivos": archivos,
        "estado": "LISTO",
    }
    (carpeta / "_MANIFEST.json").write_text(
        json.dumps(manifiesto, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    destino = Path(sys.argv[1] if len(sys.argv) > 1 else "lotes")
    for lote in LOTES:
        escribir_lote(destino, *lote)
    print(f"{len(LOTES)} lotes escritos en {destino}/")
