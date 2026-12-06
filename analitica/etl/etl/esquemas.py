"""Esquemas explícitos del ETL (E2-5). Nada se infiere: si el lote no trae lo que dice el contrato, el registro va a
cuarentena con su motivo.

Hay dos niveles de esquema:

1. **Esquema de lectura** (`CRUDO`): los tipos JSON del contrato 1 (docs/etapa2/01-contrato-lote-crudo.md). Las marcas
   de tiempo se leen como texto y se convierten después con un formato fijo (`FORMATO_TS`), para que una fecha mal
   escrita sea un motivo de cuarentena (`formato_invalido`) y no un nulo silencioso ni una interpretación tolerante.
2. **Esquema de salida** (`CITA_NORMALIZADA` y las dimensiones): tipos de Spark ya convertidos, con los campos que se
   calculan con la zona horaria de la clínica.
"""

from datetime import date

from pyspark.sql.types import (
    BooleanType,
    DateType,
    DoubleType,
    IntegerType,
    StringType,
    StructField,
    StructType,
    TimestampType,
)

# Versiones del formato del lote que este ETL sabe leer (manifiesto, `esquema_version`).
ESQUEMAS_CONOCIDOS = {1}

# Los cuatro archivos de un lote, en el orden del contrato 1, con la entidad que va en `etl_cuarentena.entidad`.
ARCHIVOS = {
    "citas.jsonl": "cita",
    "clinicas.jsonl": "clinica",
    "profesionales.jsonl": "profesional",
    "servicios.jsonl": "servicio",
}

# Contrato 1: UTC, ISO 8601, microsegundos y `Z`. Ej.: 2026-12-01T15:30:00.123456Z. `X` acepta la `Z` como +00:00, así
# que la conversión no depende de la zona de la sesión.
FORMATO_TS = "yyyy-MM-dd'T'HH:mm:ss.SSSSSSX"

ESTADOS = ("RESERVADA", "ATENDIDA", "AUSENTE", "CANCELADA", "REPROGRAMADA")

# Estados con desenlace: su fecha de cierre es `actualizada_en` (o `cancelada_en` si es CANCELADA). RESERVADA no cierra.
# Con `version = 1` (anterior a la migración 012) el cierre es desconocido, salvo CANCELADA (ver calidad.validar_citas).
ESTADOS_CERRADOS = ("ATENDIDA", "AUSENTE", "CANCELADA", "REPROGRAMADA")

# UUID en texto y en minúscula (contrato 1). Se valida después de pasar a minúscula: una mayúscula se normaliza, no se
# rechaza.
PATRON_UUID = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"

# Rango de dim_fecha (contrato 2, sección 2). Una cita con una fecha local fuera de él va a cuarentena con
# `fecha_fuera_de_rango`: el hecho no puede apuntar a una fecha que la dimensión no tiene.
FECHA_MIN = date(2024, 1, 1)
FECHA_MAX = date(2028, 12, 31)


def _s(nombre):
    return StructField(nombre, StringType())


# ---------------------------------------------------------------- lectura (contrato 1)

CRUDO = {
    "cita": StructType(
        [
            _s("cita_id"),
            _s("clinica_id"),
            _s("profesional_id"),
            _s("servicio_id"),
            _s("estado"),
            _s("inicio"),
            _s("fin"),
            _s("creada_en"),
            _s("cancelada_en"),
            _s("actualizada_en"),
            _s("cita_origen_id"),
            StructField("version", IntegerType()),
        ]
    ),
    "clinica": StructType(
        [_s("clinica_id"), _s("nombre"), _s("identificador"), _s("zona_horaria")]
    ),
    "profesional": StructType(
        [
            _s("profesional_id"),
            _s("clinica_id"),
            _s("nombre"),
            _s("especialidad"),
            StructField("activo", BooleanType()),
        ]
    ),
    "servicio": StructType(
        [
            _s("servicio_id"),
            _s("clinica_id"),
            _s("nombre"),
            _s("especialidad"),
            StructField("duracion_minutos", IntegerType()),
            StructField("activo", BooleanType()),
        ]
    ),
}

# Campos de texto del lote que en realidad son marcas de tiempo UTC.
TIMESTAMPS = {"cita": ("inicio", "fin", "creada_en", "cancelada_en", "actualizada_en")}

# Campos que son UUID (se normalizan a minúscula y se validan con PATRON_UUID).
UUIDS = {
    "cita": ("cita_id", "clinica_id", "profesional_id", "servicio_id", "cita_origen_id"),
    "clinica": ("clinica_id",),
    "profesional": ("profesional_id", "clinica_id"),
    "servicio": ("servicio_id", "clinica_id"),
}

# Campos que no pueden ser nulos (contrato 1, columna "Nulo").
OBLIGATORIOS = {
    "cita": (
        "cita_id",
        "clinica_id",
        "profesional_id",
        "servicio_id",
        "estado",
        "inicio",
        "fin",
        "creada_en",
        "actualizada_en",
        "version",
    ),
    "clinica": ("clinica_id", "nombre", "identificador", "zona_horaria"),
    "profesional": ("profesional_id", "clinica_id", "nombre", "especialidad", "activo"),
    "servicio": (
        "servicio_id",
        "clinica_id",
        "nombre",
        "especialidad",
        "duracion_minutos",
        "activo",
    ),
}

# La clave de negocio de cada entidad: va en `etl_cuarentena.clave`.
CLAVE = {
    "cita": "cita_id",
    "clinica": "clinica_id",
    "profesional": "profesional_id",
    "servicio": "servicio_id",
}

# ---------------------------------------------------------------- salida

_TS = TimestampType()

CITA_NORMALIZADA = StructType(
    [
        StructField("lote_id", StringType()),
        StructField("cita_id", StringType()),
        StructField("clinica_id", StringType()),
        StructField("profesional_id", StringType()),
        StructField("servicio_id", StringType()),
        StructField("estado", StringType()),
        StructField("inicio", _TS),  # UTC
        StructField("fin", _TS),  # UTC
        StructField("creada_en", _TS),  # UTC
        StructField("cancelada_en", _TS),  # UTC
        StructField("actualizada_en", _TS),  # UTC
        StructField("cerrada_en", _TS),  # UTC; nulo si sigue RESERVADA
        StructField("cita_origen_id", StringType()),
        StructField("version", IntegerType()),
        StructField("zona_horaria", StringType()),  # de la clínica, la que se usó para lo local
        StructField("fecha_atencion", DateType()),  # local
        StructField("fecha_creacion", DateType()),  # local
        StructField("fecha_cierre", DateType()),  # local; nula si sigue RESERVADA
        StructField("fecha_atencion_key", IntegerType()),  # aaaammdd
        StructField("fecha_creacion_key", IntegerType()),  # aaaammdd
        StructField("fecha_cierre_key", IntegerType()),  # aaaammdd; -1 si sigue RESERVADA
        StructField("anio_mes_atencion", StringType()),  # yyyy-MM local: la partición de fact_cita
        StructField("anticipacion_horas", DoubleType()),
        StructField("duracion_minutos", IntegerType()),
    ]
)

DIMENSION_NORMALIZADA = {
    "clinica": StructType([StructField("lote_id", StringType())] + list(CRUDO["clinica"].fields)),
    "profesional": StructType(
        [StructField("lote_id", StringType())] + list(CRUDO["profesional"].fields)
    ),
    "servicio": StructType([StructField("lote_id", StringType())] + list(CRUDO["servicio"].fields)),
}

# Lo que la deduplicación entrega para armar el hecho: la cita ganadora y la partición donde ya vivía (nula si es nueva).
# El hecho reconstruye tanto la partición nueva como la anterior (E2-8).
CAMBIO = StructType(
    list(CITA_NORMALIZADA.fields) + [StructField("anio_mes_anterior", StringType())]
)

# medicitas_dw.fact_cita (contrato 2, sección 3), con la columna de partición al final. Se lee con este esquema, no con
# el que Spark infiera de los archivos.
_I = IntegerType()
FACT_CITA = StructType(
    [
        StructField("cita_id", StringType()),
        StructField("clinica_id", StringType()),
        StructField("clinica_key", _I),
        StructField("profesional_key", _I),
        StructField("servicio_key", _I),
        StructField("fecha_creacion_key", _I),
        StructField("fecha_atencion_key", _I),
        StructField("fecha_cierre_key", _I),
        StructField("estado", StringType()),
        StructField("cita_origen_id", StringType()),
        StructField("cita_sucesora_id", StringType()),
        StructField("es_reservada", _I),
        StructField("es_atendida", _I),
        StructField("es_ausente", _I),
        StructField("es_cancelada", _I),
        StructField("es_reprogramada", _I),
        StructField("es_por_reprogramacion", _I),
        StructField("anticipacion_horas", DoubleType()),
        StructField("duracion_minutos", _I),
        StructField("creada_en", _TS),
        StructField("inicio_programado", _TS),
        StructField("cerrada_en", _TS),
        StructField("version_aplicada", _I),
        StructField("lote_id", StringType()),
        StructField("cargado_en", _TS),
        StructField("anio_mes_atencion", StringType()),
    ]
)

# Dimensiones del warehouse (contrato 2, sección 2). `lote_id`: el lote de la instantánea que fijó los atributos; nulo
# en la fila -1 y en los miembros inferidos. Impide que reprocesar un lote viejo sobrescriba atributos más recientes.
_FIN_DIMENSION = [StructField("es_inferido", BooleanType()), StructField("lote_id", StringType())]
DIM = {
    "clinica": StructType(
        [
            StructField("clinica_key", _I),
            StructField("clinica_id", StringType()),
            StructField("nombre", StringType()),
            StructField("identificador", StringType()),
            StructField("zona_horaria", StringType()),
            *_FIN_DIMENSION,
        ]
    ),
    "profesional": StructType(
        [
            StructField("profesional_key", _I),
            StructField("profesional_id", StringType()),
            StructField("clinica_id", StringType()),
            StructField("nombre", StringType()),
            StructField("especialidad", StringType()),
            StructField("activo", BooleanType()),
            *_FIN_DIMENSION,
        ]
    ),
    "servicio": StructType(
        [
            StructField("servicio_key", _I),
            StructField("servicio_id", StringType()),
            StructField("clinica_id", StringType()),
            StructField("nombre", StringType()),
            StructField("especialidad", StringType()),
            StructField("duracion_minutos", _I),
            StructField("activo", BooleanType()),
            *_FIN_DIMENSION,
        ]
    ),
}

DIM_FECHA = StructType(
    [
        StructField("fecha_key", _I),
        StructField("fecha", DateType()),
        StructField("anio", _I),
        StructField("trimestre", _I),
        StructField("mes", _I),
        StructField("nombre_mes", StringType()),
        StructField("anio_mes", StringType()),
        StructField("semana_iso", _I),
        StructField("dia_semana", _I),
        StructField("nombre_dia", StringType()),
        StructField("es_fin_de_semana", BooleanType()),
    ]
)

# Valores de la fila -1 ("Desconocido / No aplica") y de un miembro inferido (contrato 2, sección 2).
DESCONOCIDO = "Desconocido"
PENDIENTE = "Pendiente"

# Qué pasa con cada cita válida al compararla con lo que ya está en el warehouse y con las demás de la misma ejecución.
APLICADA = "APLICADA"  # versión mayor que la aplicada (o cita nueva) y la mayor de la ejecución: cambia el hecho
REPETIDA = "REPETIDA"  # misma versión que la que gana: duplicado dentro del lote, relectura del corte o lote repetido
ATRASADA = "ATRASADA"  # versión menor que la que ya está o que otra de la misma ejecución: no revierte nada

# Forma de las filas rechazadas: la de medicitas_dw.etl_cuarentena (contrato 2, sección 4).
CUARENTENA = StructType(
    [
        StructField("lote_id", StringType()),
        StructField("entidad", StringType()),
        StructField("clave", StringType()),
        StructField("motivo", StringType()),
        StructField("registro", StringType()),
        StructField("detectado_en", _TS),
    ]
)

# Tablas de control (contrato 2, sección 4).
ETL_LOTE = StructType(
    [
        StructField("lote_id", StringType()),
        StructField("tipo", StringType()),
        StructField("ventana_desde", _TS),
        StructField("corte", _TS),
        StructField("registros_leidos", _I),
        StructField("registros_validos", _I),
        StructField("registros_rechazados", _I),
        StructField("registros_aplicados", _I),
        StructField("estado_aplicacion", StringType()),
        StructField("dag_run_id", StringType()),
        StructField("iniciado_en", _TS),
        StructField("terminado_en", _TS),
    ]
)
ETL_PUBLICACION = StructType(
    [
        StructField("lote_id", StringType()),
        StructField("particion", StringType()),
        StructField("estado", StringType()),
        StructField("actualizado_en", _TS),
    ]
)
ETL_ULTIMA_CARGA = StructType(
    [
        StructField("ultimo_lote_id", StringType()),
        StructField("completada_en", _TS),
        StructField("estado_capa", StringType()),
    ]
)

# Todas las tablas de medicitas_dw: de aquí sale el DDL que se registra en el metastore (catalogo.py).
TABLAS = {
    "dim_fecha": DIM_FECHA,
    "dim_clinica": DIM["clinica"],
    "dim_profesional": DIM["profesional"],
    "dim_servicio": DIM["servicio"],
    "fact_cita": FACT_CITA,
    "etl_lote": ETL_LOTE,
    "etl_cuarentena": CUARENTENA,
    "etl_publicacion": ETL_PUBLICACION,
    "etl_ultima_carga": ETL_ULTIMA_CARGA,
}
PARTICION = {"fact_cita": "anio_mes_atencion"}

# ---------------------------------------------------------------- motivos de cuarentena
# Un registro puede tener varios problemas; se registra el PRIMERO de esta lista que aplique. El orden va de lo más
# básico (no se puede leer) a lo más específico (las reglas de negocio), para que el motivo explique la causa raíz.
MOTIVOS = (
    "json_invalido",  # la línea no es un objeto JSON
    "formato_invalido",  # el campo está, pero no tiene el tipo o el formato del contrato
    "campo_obligatorio_nulo",  # falta un campo obligatorio, o viene en null
    "uuid_invalido",  # un identificador no es un UUID
    "estado_desconocido",  # cita: estado fuera de los cinco del OLTP
    "version_invalida",  # cita: version < 1 (el OLTP empieza en 1)
    "fin_antes_de_inicio",  # cita: fin <= inicio (CHECK del OLTP)
    "cancelacion_inconsistente",  # cita: CANCELADA sin cancelada_en, u otro estado con cancelada_en
    "cita_origen_invalida",  # cita: se reprograma a sí misma
    "zona_horaria_invalida",  # clínica: la zona no es un identificador IANA conocido
    "duracion_invalida",  # servicio: duracion_minutos <= 0
    "zona_horaria_desconocida",  # cita: su clínica no llegó (válida) en el lote, no hay hora local que calcular
    "fecha_fuera_de_rango",  # cita: una fecha local cae fuera de dim_fecha
)
