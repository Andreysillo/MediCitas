"""CA2: el recorrido real, de la API de la Etapa 1 al warehouse, con el DAG real extrayendo del OLTP.

Preparación: la pila desechable con la semilla del OLTP. Las operaciones entran por la API de agenda, por el gateway y con
el token de Keycloak de `san-rafael-recepcion`, igual que en el sistema. Entre una y otra, el DAG con `extraer = true`
saca un lote del OLTP y lo publica. Tres ejecuciones:

    0. la carga inicial (la semilla completa)
    1. tras reservar dos citas (A y R)
    2. tras cancelar A, reprogramar R (nace R2) y registrar el desenlace de una cita de hoy que ya pasó (F)

Resultado esperado: lo que respondió la API (ids, profesional, servicio, horas) es lo que queda en `fact_cita`, una fila
por cita, con la versión de cada cambio. Las fechas locales se calculan con la zona de las clínicas de la semilla
(`America/Costa_Rica`, db/seed/001_catalogos.sql), no con el ETL.

Este archivo corre después de test_conjunto_control.py (orden alfabético): esas pruebas esperan un warehouse con solo el
conjunto de control, y la semilla agrega tres clínicas más. Si se corre solo (`-k ca2`), la ejecución 0 hace la carga
inicial.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
import requests

GATEWAY = "http://web"
USUARIO, CLAVE = (
    "san-rafael-recepcion",
    "medicitas123",
)  # usuario de prueba del realm (README, "Usuarios de prueba")
ZONA = ZoneInfo("America/Costa_Rica")
RECEPCIONES = ("san-rafael-recepcion", "del-valle-recepcion", "los-robles-recepcion")
COLUMNAS = (
    "cita_id",
    "clinica",
    "profesional_id",
    "servicio_id",
    "estado",
    "version_aplicada",
    "es_reservada",
    "es_atendida",
    "es_cancelada",
    "es_reprogramada",
    "es_por_reprogramacion",
    "cita_origen_id",
    "cita_sucesora_id",
    "fecha_creacion_key",
    "fecha_atencion_key",
    "fecha_cierre_key",
    "creada_en",
    "inicio_programado",
    "cerrada_en",
    "anticipacion_horas",
    "lote_id",
    "anio_mes_atencion",
)


class Api:
    """La API de la Etapa 1 por el gateway, con el token de Keycloak de un usuario de prueba."""

    def __init__(self, usuario: str):
        self.usuario = usuario
        self.sesion = requests.Session()
        self._entrar()

    def _entrar(self) -> None:
        r = requests.post(
            f"{GATEWAY}/auth/realms/medicitas/protocol/openid-connect/token",
            timeout=30,
            data={
                "grant_type": "password",
                "client_id": "medicitas-api",
                "username": self.usuario,
                "password": CLAVE,
            },
        )
        r.raise_for_status()
        self.sesion.headers["Authorization"] = f"Bearer {r.json()['access_token']}"

    def pedir(self, metodo: str, ruta: str, **kw) -> requests.Response:
        r = self.sesion.request(metodo, f"{GATEWAY}/api{ruta}", timeout=30, **kw)
        if (
            r.status_code == 401
        ):  # el token vence a los pocos minutos y entre una ejecución del DAG y otra pasan varios
            self._entrar()
            r = self.sesion.request(metodo, f"{GATEWAY}/api{ruta}", timeout=30, **kw)
        return r

    def get(self, ruta: str, **params):
        r = self.pedir("GET", ruta, params=params)
        r.raise_for_status()
        return r.json()

    def post(self, ruta: str, cuerpo: dict, esperado: int = 200) -> dict:
        r = self.pedir("POST", ruta, json=cuerpo)
        assert r.status_code == esperado, f"POST {ruta}: {r.status_code} {r.text}"
        return r.json()


def utc(texto: str) -> datetime:
    """Un instante de la API, como lo devuelve el Thrift Server: UTC sin zona."""
    return datetime.fromisoformat(texto).astimezone(timezone.utc).replace(tzinfo=None)


def dia_local(texto: str) -> int:
    """aaaammdd del día en la hora de la clínica, como fecha_*_key."""
    return int(datetime.fromisoformat(texto).astimezone(ZONA).strftime("%Y%m%d"))


def espacios(api: Api, desde, dias: int = 7):
    """(servicio, profesional, inicio) libres desde `desde`, en el orden en que la API los ofrece."""
    for servicio in api.get("/plataforma/servicios"):
        if not servicio["activo"]:
            continue
        for oferta in api.get(
            f"/agenda/servicios/{servicio['id']}/disponibilidad", desde=str(desde), dias=dias
        ):
            for dia in oferta["dias"]:
                for inicio in dia["espacios"]:
                    yield servicio, oferta["profesional"], inicio


def reservar(api: Api) -> dict:
    """POST /citas en el primer espacio libre desde mañana, con un paciente que esté libre a esa hora (I2)."""
    manana = datetime.now(ZONA).date() + timedelta(days=1)
    pacientes = api.get("/plataforma/pacientes")["pacientes"][:20]
    for servicio, profesional, inicio in espacios(api, manana):
        for paciente in pacientes:
            r = api.pedir(
                "POST",
                "/agenda/citas",
                json={
                    "profesional_id": profesional["id"],
                    "inicio": inicio,
                    "paciente_id": paciente["id"],
                    "servicio_id": servicio["id"],
                },
            )
            if r.status_code == 201:
                return r.json()
            assert (
                r.status_code == 409
            ), r.text  # el paciente ya tiene otra cita a esa hora: se prueba con otro
    pytest.fail("ningún espacio libre en la semana para reservar")


def reprogramar(api: Api, cita: dict) -> dict:
    """POST /citas/{id}/reprogramar a otro espacio del mismo profesional, al menos dos días después."""
    desde = datetime.fromisoformat(cita["inicio"]).astimezone(ZONA).date() + timedelta(days=2)
    for servicio, profesional, inicio in espacios(api, desde):
        if servicio["id"] == cita["servicio_id"] and profesional["id"] == cita["profesional_id"]:
            r = api.pedir(
                "POST",
                f"/agenda/citas/{cita['id']}/reprogramar",
                json={"profesional_id": profesional["id"], "inicio": inicio},
            )
            if r.status_code == 201:
                return r.json()
            assert r.status_code == 409, r.text
    pytest.fail("ningún espacio del mismo profesional para reprogramar")


def pendiente_de_desenlace() -> tuple[Api, dict] | None:
    """Una cita de hoy cuya hora ya pasó y sigue RESERVADA: el desenlace solo se registra después del inicio. La semilla
    deja así una de cada cuatro de las de hoy (db/seed/002_pacientes_citas.sql); antes de abrir las clínicas no hay.
    """
    hoy, ahora = datetime.now(ZONA).date(), datetime.now(timezone.utc)
    for usuario in RECEPCIONES:
        api = Api(usuario)
        for cita in api.get("/agenda/agenda", fecha=str(hoy)):
            if cita["estado"] == "RESERVADA" and datetime.fromisoformat(cita["inicio"]) < ahora:
                return api, cita
    return None


@dataclass
class Recorrido:
    airflow: object
    spark_sql: object
    lotes: list[str] = field(default_factory=list)  # el lote de cada ejecución
    citas: dict[str, dict] = field(default_factory=dict)  # A, R, R2, F: lo que respondió la API
    filas: list[dict[str, list[dict]]] = field(
        default_factory=list
    )  # tras cada ejecución: id -> filas del hecho

    def pipeline(self) -> None:
        """El DAG completo: extrae del OLTP, transforma, valida y publica."""
        ejecucion = self.airflow.ejecutar({"extraer": True})
        assert ejecucion.estado == "success", ejecucion.tareas
        [lote] = ejecucion.json("transformar")["lotes"]
        self.lotes.append(lote)
        ids = ", ".join(f"'{c['id']}'" for c in self.citas.values())
        filas = self.spark_sql(f"""
            SELECT f.cita_id, c.identificador, p.profesional_id, s.servicio_id, f.estado, f.version_aplicada,
                   f.es_reservada, f.es_atendida, f.es_cancelada, f.es_reprogramada, f.es_por_reprogramacion,
                   f.cita_origen_id, f.cita_sucesora_id, f.fecha_creacion_key, f.fecha_atencion_key, f.fecha_cierre_key,
                   f.creada_en, f.inicio_programado, f.cerrada_en, f.anticipacion_horas, f.lote_id, f.anio_mes_atencion
              FROM medicitas_dw.fact_cita f
              JOIN medicitas_dw.dim_clinica     c ON c.clinica_key = f.clinica_key
              JOIN medicitas_dw.dim_profesional p ON p.profesional_key = f.profesional_key
              JOIN medicitas_dw.dim_servicio    s ON s.servicio_key = f.servicio_key
             WHERE f.cita_id IN ({ids or "''"})""")
        por_id = {}
        for fila in filas:
            por_id.setdefault(fila[0], []).append(dict(zip(COLUMNAS, fila)))
        self.filas.append(por_id)

    def fila(self, ejecucion: int, nombre: str) -> dict:
        """La única fila de esa cita en el hecho tras esa ejecución. Más de una sería una cita duplicada."""
        [fila] = self.filas[ejecucion][self.citas[nombre]["id"]]
        return fila


@pytest.fixture(scope="module")
def recorrido(airflow, spark_sql) -> Recorrido:
    r = Recorrido(airflow, spark_sql)
    r.pipeline()  # 0: la carga inicial, o lo que haya pendiente

    api = Api(USUARIO)
    r.citas["A"] = reservar(api)
    r.citas["R"] = reservar(api)
    encontrada = pendiente_de_desenlace()
    if encontrada:
        api_f, r.citas["F"] = encontrada
    r.pipeline()  # 1

    r.citas["A"] = api.post(
        f"/agenda/citas/{r.citas['A']['id']}/cancelar", {"motivo": "Prueba CA2 de punta a punta"}
    )
    r.citas["R2"] = reprogramar(api, r.citas["R"])
    if encontrada:
        r.citas["F"] = api_f.post(
            f"/agenda/citas/{r.citas['F']['id']}/desenlace", {"desenlace": "ATENDIDA"}
        )
    r.pipeline()  # 2
    return r


def comprobar_reservada(fila: dict, cita: dict, lote: str) -> None:
    """La cita tal como la creó la API: mismo id, profesional, servicio y horas; versión 1, sin cierre."""
    assert (fila["cita_id"], fila["clinica"], fila["profesional_id"], fila["servicio_id"]) == (
        cita["id"],
        "san-rafael",
        cita["profesional_id"],
        cita["servicio_id"],
    )
    assert (fila["estado"], fila["version_aplicada"], fila["es_reservada"], fila["lote_id"]) == (
        "RESERVADA",
        1,
        1,
        lote,
    )
    assert (fila["inicio_programado"], fila["creada_en"]) == (
        utc(cita["inicio"]),
        utc(cita["creada_en"]),
    )
    assert (fila["fecha_atencion_key"], fila["fecha_creacion_key"]) == (
        dia_local(cita["inicio"]),
        dia_local(cita["creada_en"]),
    )
    assert fila["anio_mes_atencion"] == datetime.fromisoformat(cita["inicio"]).astimezone(
        ZONA
    ).strftime("%Y-%m")
    assert (fila["cerrada_en"], fila["fecha_cierre_key"]) == (None, -1)
    horas = (utc(cita["inicio"]) - utc(cita["creada_en"])).total_seconds() / 3600
    assert fila["anticipacion_horas"] == pytest.approx(horas)


def test_ca2_una_cita_creada_y_cancelada_desde_la_api_llega_al_warehouse(recorrido):
    """CA2, E2-1, E2-8. Reservada por la API: aparece en el hecho con la ejecución siguiente. Cancelada por la API: la
    misma fila pasa a CANCELADA con la versión 2, sin que aparezca otra."""
    cita = recorrido.citas["A"]  # la respuesta de la API al cancelar
    comprobar_reservada(recorrido.fila(1, "A"), cita, recorrido.lotes[1])

    fila = recorrido.fila(2, "A")
    assert (
        fila["estado"],
        fila["version_aplicada"],
        fila["es_cancelada"],
        fila["es_reservada"],
    ) == ("CANCELADA", 2, 1, 0)
    assert fila["lote_id"] == recorrido.lotes[2]
    assert fila["cerrada_en"] == utc(cita["cancelada_en"])
    assert fila["fecha_cierre_key"] == dia_local(cita["cancelada_en"])
    assert fila["inicio_programado"] == utc(cita["inicio"])  # lo demás no cambia


def test_ca2_una_cita_finalizada_desde_la_api_llega_al_warehouse(recorrido):
    """CA2, E2-1, E2-8. Una cita de la semilla que ya pasó, RESERVADA en la carga inicial, se marca ATENDIDA por la API:
    la misma fila pasa a ATENDIDA con la versión 2 y la fecha de cierre del momento en que se marcó.
    """
    if "F" not in recorrido.citas:
        pytest.skip(
            "hoy no hay una cita de la semilla pendiente de desenlace (se corrió antes de abrir las clínicas)"
        )
    antes, despues = recorrido.fila(1, "F"), recorrido.fila(2, "F")
    assert (antes["estado"], antes["version_aplicada"]) == ("RESERVADA", 1)
    assert (despues["estado"], despues["version_aplicada"], despues["es_atendida"]) == (
        "ATENDIDA",
        2,
        1,
    )
    assert (
        despues["cita_id"] == recorrido.citas["F"]["id"]
        and despues["lote_id"] == recorrido.lotes[2]
    )
    # La API no devuelve la hora del desenlace: se toma la del warehouse. No se compara con "hoy" porque la suite
    # puede cruzar la medianoche entre el desenlace y esta comprobación.
    cierre = despues["cerrada_en"].replace(tzinfo=timezone.utc)
    assert timedelta(0) <= datetime.now(timezone.utc) - cierre < timedelta(hours=2)
    assert despues["fecha_cierre_key"] == int(cierre.astimezone(ZONA).strftime("%Y%m%d"))


def test_ca2_la_reprogramacion_concilia_las_identidades_de_las_dos_citas(recorrido):
    """CA2, E2-8. La reprogramación por la API deja dos citas con identidad propia: la original REPROGRAMADA y la nueva
    RESERVADA, enlazadas en los dos sentidos. La nueva usa su propia fecha de creación (E2-9 d)."""
    original, nueva = recorrido.citas["R"], recorrido.citas["R2"]
    assert (
        nueva["id"] != original["id"] and nueva["cita_origen_id"] == original["id"]
    )  # lo que dice el OLTP
    comprobar_reservada(recorrido.fila(1, "R"), original, recorrido.lotes[1])

    fila_original, fila_nueva = recorrido.fila(2, "R"), recorrido.fila(2, "R2")
    assert (
        fila_original["estado"],
        fila_original["version_aplicada"],
        fila_original["es_reprogramada"],
    ) == ("REPROGRAMADA", 2, 1)
    assert fila_original["cerrada_en"] is not None
    assert (fila_original["cita_sucesora_id"], fila_nueva["cita_origen_id"]) == (
        nueva["id"],
        original["id"],
    )
    assert fila_nueva["es_por_reprogramacion"] == 1 and fila_nueva["cita_sucesora_id"] is None
    comprobar_reservada(fila_nueva, nueva, recorrido.lotes[2])
    # La original conserva su hora y la nueva tiene la suya: son dos citas, no una que se movió.
    assert (
        fila_original["inicio_programado"]
        == utc(original["inicio"])
        != fila_nueva["inicio_programado"]
    )
