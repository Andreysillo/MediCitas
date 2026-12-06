"""Generador del conjunto de RENDIMIENTO de la Etapa 2 (§4 del enunciado, E2-12). Diseño: docs/etapa2/08-rendimiento.md.

Uso (dentro del contenedor de Airflow, donde están PySpark y el extractor):

    python /opt/analitica/rendimiento/generar_rendimiento.py --citas 300000 --semilla 2026

Escribe una carga inicial y varios incrementales en <destino>/crudo/lotes/, con el formato EXACTO del contrato 1: usa
`extraccion.escribir_lote`, la misma función que el extractor real. Por defecto el destino es /data/rendimiento, aparte
de los lotes reales (/data/crudo): el experimento de E2-12 corre el ETL con DATA_ROOT=/data/rendimiento y su warehouse
queda también aparte. Nunca llega al dashboard.

Los datos imitan lo que produce el OLTP real, con el trabajo que de verdad hace el ETL:
  - citas que nacen en un lote (versión 1) y cambian de estado en otro (versión 2);
  - reprogramaciones: la original pasa a REPROGRAMADA y nace otra con `cita_origen_id`;
  - un porcentaje ajustable de líneas duplicadas y de versiones atrasadas (una v1 que llega después de su v2).
No trae registros inválidos: esos ya los cubre el conjunto de control, y el extractor real no los produce.

Determinista: la misma semilla y los mismos parámetros producen los mismos bytes. Cada cita se genera con su propio
generador aleatorio, sembrado con (semilla, número de cita), así que se puede volver a generar en cada lote sin
guardarla: la memoria no crece con el volumen.

Solo datos sintéticos, sin nombres de personas reales ni datos de pacientes (E2-10).
"""

import argparse
import bisect
import json
import random
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import extraccion

UTC = timezone.utc

# Zonas de las clínicas, en rotación: al menos dos distintas, para que la conversión a hora local trabaje de verdad.
ZONAS = ["America/Costa_Rica", "America/Bogota", "America/Mexico_City"]

# (especialidad, servicio, duración en minutos). Cada clínica tiene las cuatro.
ESPECIALIDADES = [
    ("Medicina General", "Consulta general", 30),
    ("Pediatría", "Control pediátrico", 30),
    ("Dermatología", "Consulta dermatológica", 45),
    ("Odontología", "Limpieza dental", 60),
]

# Cómo termina una cita cuya hora ya pasó al último corte. El resto de los parámetros está en la línea de comandos.
DESENLACES = [("ATENDIDA", 0.70), ("AUSENTE", 0.10), ("CANCELADA", 0.12), ("REPROGRAMADA", 0.08)]

# Línea de tiempo. Todo cae dentro del rango de dim_fecha (2024-01-01 a 2028-12-31, contrato 2): si no, el ETL mandaría
# las citas a cuarentena por `fecha_fuera_de_rango` y el experimento no mediría lo que debe.
PRIMER_INICIO = datetime(2025, 1, 6, tzinfo=UTC)  # la primera cita
CORTE_INICIAL = datetime(2026, 6, 1, tzinfo=UTC)  # la carga inicial cubre todo hasta aquí
ULTIMO_CORTE = datetime(2026, 12, 1, tzinfo=UTC)  # el último incremental
ULTIMO_INICIO = datetime(
    2027, 2, 26, tzinfo=UTC
)  # citas futuras al último corte: siguen RESERVADAS
ANTICIPACION_MAXIMA = timedelta(days=60)


def _uuid(rng: random.Random) -> str:
    return str(uuid.UUID(int=rng.getrandbits(128), version=4))


def catalogo(semilla: int, clinicas: int, profesionales: int) -> dict[str, list[dict]]:
    """Clínicas, profesionales y servicios: las instantáneas completas que lleva cada lote (contrato 1)."""
    rng = random.Random(f"catalogo:{semilla}")
    salida = {"clinicas.jsonl": [], "profesionales.jsonl": [], "servicios.jsonl": []}
    for c in range(1, clinicas + 1):
        clinica_id = _uuid(rng)
        salida["clinicas.jsonl"].append(
            {
                "clinica_id": clinica_id,
                "nombre": f"Clínica sintética {c}",
                "identificador": f"sintetica-{c}",
                "zona_horaria": ZONAS[(c - 1) % len(ZONAS)],
            }
        )
        for especialidad, servicio, minutos in ESPECIALIDADES:
            salida["servicios.jsonl"].append(
                {
                    "servicio_id": _uuid(rng),
                    "clinica_id": clinica_id,
                    "nombre": servicio,
                    "especialidad": especialidad,
                    "duracion_minutos": minutos,
                    "activo": True,
                }
            )
        for p in range(1, profesionales + 1):
            especialidad = ESPECIALIDADES[(p - 1) % len(ESPECIALIDADES)][0]
            salida["profesionales.jsonl"].append(
                {
                    "profesional_id": _uuid(rng),
                    "clinica_id": clinica_id,
                    "nombre": f"Profesional {p} de la clínica {c}",
                    "especialidad": especialidad,
                    "activo": True,
                }
            )
    return salida


def cortes(incrementales: int) -> list[datetime]:
    """El corte de la carga inicial y los de los incrementales, repartidos por igual hasta el último corte."""
    paso = (ULTIMO_CORTE - CORTE_INICIAL) / incrementales
    return [CORTE_INICIAL + paso * k for k in range(incrementales + 1)]


def _lote_de(instante: datetime, todos_los_cortes: list[datetime]) -> int | None:
    """En qué lote entra un cambio: el primero cuyo corte es igual o posterior. None si ocurrió después del último."""
    k = bisect.bisect_left(todos_los_cortes, instante)
    return k if k < len(todos_los_cortes) else None


class Generador:
    def __init__(
        self,
        semilla: int,
        citas: int,
        clinicas: int,
        profesionales: int,
        incrementales: int,
        duplicados: float,
        atrasadas: float,
    ):
        self.semilla, self.citas = semilla, citas
        self.duplicados, self.atrasadas = duplicados, atrasadas
        self.catalogo = catalogo(semilla, clinicas, profesionales)
        self.cortes = cortes(incrementales)
        # Por especialidad, qué servicio y qué profesionales tiene cada clínica: una cita siempre combina un profesional
        # con un servicio de su especialidad, como exige la llave foránea del OLTP (profesional_servicio).
        self._agenda = []
        for clinica in self.catalogo["clinicas.jsonl"]:
            cid = clinica["clinica_id"]
            for especialidad, _, minutos in ESPECIALIDADES:
                servicio = next(
                    s
                    for s in self.catalogo["servicios.jsonl"]
                    if s["clinica_id"] == cid and s["especialidad"] == especialidad
                )
                profes = [
                    p["profesional_id"]
                    for p in self.catalogo["profesionales.jsonl"]
                    if p["clinica_id"] == cid and p["especialidad"] == especialidad
                ]
                self._agenda.append((cid, servicio["servicio_id"], minutos, profes))

    def _versiones(self, i: int) -> list[tuple[int, dict]]:
        """Las versiones de la cita número i (y de su sucesora, si se reprograma), cada una con el lote en que entra.

        Una cita nace en un lote con versión 1 y, si su desenlace ocurre antes del último corte, cambia en ese mismo
        lote o en uno posterior con versión 2. Si las dos caen en el mismo lote, solo viaja la 2: el extractor manda el
        último estado confirmado, no los intermedios."""
        rng = random.Random(f"cita:{self.semilla}:{i}")
        clinica_id, servicio_id, minutos, profes = self._agenda[rng.randrange(len(self._agenda))]
        segundos = int((ULTIMO_INICIO - PRIMER_INICIO).total_seconds())
        inicio = PRIMER_INICIO + timedelta(minutes=30 * (rng.randrange(segundos) // 1800))
        creada = inicio - timedelta(
            minutes=rng.randrange(60, int(ANTICIPACION_MAXIMA.total_seconds() // 60))
        )
        base = {
            "cita_id": _uuid(rng),
            "clinica_id": clinica_id,
            "profesional_id": rng.choice(profes),
            "servicio_id": servicio_id,
        }
        return self._ciclo(rng, base, inicio, minutos, creada, origen=None)

    def _ciclo(self, rng, base, inicio, minutos, creada, origen) -> list[tuple[int, dict]]:
        nace = _lote_de(creada, self.cortes)
        if nace is None:
            return []  # se creó después del último corte: todavía no se extrae
        fila = {
            **base,
            "estado": "RESERVADA",
            "inicio": inicio,
            "fin": inicio + timedelta(minutes=minutos),
            "creada_en": creada,
            "cancelada_en": None,
            "actualizada_en": creada,
            "cita_origen_id": origen,
            "version": 1,
        }

        # Desenlace. Una cita que ya pasó tiene uno; una futura solo puede haberse cancelado o reprogramado antes.
        # La sucesora no se vuelve a reprogramar: en el OLTP, REPROGRAMADA siempre deja otra cita, y aquí se reprograma
        # una sola vez.
        opciones = (
            DESENLACES if origen is None else [d for d in DESENLACES if d[0] != "REPROGRAMADA"]
        )
        estado = rng.choices([e for e, _ in opciones], [p for _, p in opciones])[0]
        if estado in ("ATENDIDA", "AUSENTE"):
            cuando = inicio + timedelta(minutes=minutos)  # se registra al terminar la consulta
        else:
            cuando = creada + (inicio - creada) * rng.uniform(
                0.1, 0.9
            )  # entre la reserva y la hora de la cita
        cambia = _lote_de(cuando, self.cortes) if cuando > creada else None
        if cambia is None:
            return [(nace, fila)]  # sigue RESERVADA en el último corte

        final = {
            **fila,
            "estado": estado,
            "actualizada_en": cuando,
            "version": 2,
            "cancelada_en": cuando if estado == "CANCELADA" else None,
        }
        versiones = [(cambia, final)] if cambia == nace else [(nace, fila), (cambia, final)]

        if estado == "REPROGRAMADA" and origen is None:
            # La sucesora nace en la misma transacción que marca la original (RF10), unos días después. Se reprograma
            # una sola vez: alcanza para ejercitar cita_origen_id y cita_sucesora_id.
            nueva = inicio + timedelta(days=rng.randrange(1, 15))
            versiones += self._ciclo(
                rng, {**base, "cita_id": _uuid(rng)}, nueva, minutos, cuando, base["cita_id"]
            )
        return versiones

    def citas_del_lote(self, k: int):
        """Las líneas de citas.jsonl del lote k, generadas al vuelo (sin tener el lote en memoria)."""
        for i in range(self.citas):
            versiones = self._versiones(i)
            rng = random.Random(f"ruido:{self.semilla}:{i}")
            for lote, fila in versiones:
                if lote == k:
                    yield fila
                    if rng.random() < self.duplicados:
                        yield fila  # la misma línea dos veces en el lote: un duplicado exacto
            # Versión atrasada: la v1 de una cita vuelve a llegar en el lote SIGUIENTE al de su v2.
            if (
                len(versiones) >= 2
                and versiones[0][1]["version"] == 1
                and versiones[1][1]["version"] == 2
                and versiones[1][0] + 1 == k
                and rng.random() < self.atrasadas
            ):
                yield versiones[0][1]


def generar(
    destino: Path,
    semilla: int,
    citas: int,
    clinicas: int,
    profesionales: int,
    incrementales: int,
    duplicados: float,
    atrasadas: float,
) -> dict:
    generador = Generador(
        semilla, citas, clinicas, profesionales, incrementales, duplicados, atrasadas
    )
    extraccion.preparar_zona(destino)
    empezo = time.perf_counter()
    lotes = []
    for k, corte in enumerate(generador.cortes):
        desde = extraccion._iso(generador.cortes[k - 1]) if k else None
        filas = {"citas.jsonl": generador.citas_del_lote(k), **generador.catalogo}
        manifiesto = extraccion.escribir_lote(destino, corte, desde, filas, extraido_en=corte)
        lotes.append(
            {"lote_id": manifiesto["lote_id"], "citas": manifiesto["archivos"][0]["registros"]}
        )
    carpeta = destino / "crudo" / "lotes"
    megas = sum(f.stat().st_size for f in carpeta.rglob("*") if f.is_file()) / 1024 / 1024
    return {
        "estado": "LISTO",
        "destino": str(carpeta),
        "semilla": semilla,
        "citas_base": citas,
        "lineas_de_citas": sum(l["citas"] for l in lotes),
        "lotes": lotes,
        "mb_en_disco": round(megas, 1),
        "segundos": round(time.perf_counter() - empezo, 1),
    }


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument(
        "--destino",
        type=Path,
        default=Path("/data/rendimiento"),
        help="DATA_ROOT del experimento; los lotes quedan en <destino>/crudo/lotes (por defecto /data/rendimiento)",
    )
    p.add_argument(
        "--citas", type=int, default=300_000, help="citas base, sin contar sucesoras ni duplicados"
    )
    p.add_argument("--semilla", type=int, default=2026)
    p.add_argument("--clinicas", type=int, default=3)
    p.add_argument(
        "--profesionales",
        type=int,
        default=8,
        help="por clínica, repartidos entre las especialidades",
    )
    p.add_argument(
        "--incrementales",
        type=int,
        default=4,
        help="lotes incrementales después de la carga inicial",
    )
    p.add_argument(
        "--duplicados",
        type=float,
        default=0.02,
        help="fracción de líneas que se repiten en su lote",
    )
    p.add_argument(
        "--atrasadas", type=float, default=0.01, help="fracción de citas cuya v1 llega tras su v2"
    )
    a = p.parse_args(argv)
    if a.clinicas < 3 or a.profesionales < len(ESPECIALIDADES) or a.incrementales < 1:
        p.error(
            f"se necesitan al menos 3 clínicas (§4), {len(ESPECIALIDADES)} profesionales por clínica (uno por "
            "especialidad) y 1 incremental"
        )
    if (a.destino / "crudo" / "lotes").exists() and any((a.destino / "crudo" / "lotes").iterdir()):
        print(
            f"{a.destino}/crudo/lotes ya tiene lotes: bórralos antes de generar otro conjunto",
            file=sys.stderr,
        )
        return 1
    print(
        json.dumps(
            generar(
                a.destino,
                a.semilla,
                a.citas,
                a.clinicas,
                a.profesionales,
                a.incrementales,
                a.duplicados,
                a.atrasadas,
            ),
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
