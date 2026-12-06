"""Validación de campos, cuarentena con motivo y normalización de fechas y zonas horarias (E2-5).

Recorrido de un registro:

    línea del .jsonl ──► _leer: from_json con el esquema explícito + json_tuple para saber qué claves venían
                     ──► normalizar: trim, UUID en minúscula, estado en mayúscula, texto vacío = nulo,
                                     marcas de tiempo con FORMATO_TS (UTC)
                     ──► (citas) zona horaria de su clínica ──► fechas locales, partición, anticipación, duración
                     ──► reglas, en el orden de esquemas.MOTIVOS ──► motivo = la primera que aplica
                     ──► motivo nulo: válida          motivo no nulo: cuarentena, con la línea original intacta

Todo es una sola consulta de Spark por entidad: ni pandas ni bucles de Python sobre los registros. Los únicos bucles de
Python recorren la lista fija de CAMPOS del esquema para construir las expresiones.

Nada se descarta en silencio: cada línea leída termina en `validas` o en `rechazadas`, nunca en ambas ni en ninguna
(leídos = válidos + rechazados).

La deduplicación por versión NO se hace aquí sino en versiones.py: este módulo deja pasar duplicados y versiones
atrasadas tal cual, porque son registros válidos.
"""

from dataclasses import dataclass, field
from functools import reduce

from pyspark.sql import Column, DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.types import StringType

from etl import esquemas as E
from etl.lotes import Lectura
from etl.versiones import vigentes

DIMENSIONES = ("clinica", "profesional", "servicio")


@dataclass
class Validado:
    validas: DataFrame
    rechazadas: DataFrame  # con la forma de etl_cuarentena (esquemas.CUARENTENA)
    materializado: DataFrame | None = None


@dataclass
class Preparado:
    citas: DataFrame  # esquemas.CITA_NORMALIZADA; todavía con duplicados y versiones atrasadas
    clinicas: DataFrame
    profesionales: DataFrame
    servicios: DataFrame
    cuarentena: DataFrame  # los rechazos de las cuatro entidades
    materializados: list[DataFrame] = field(
        default_factory=list
    )  # quien llamó a preparar los libera (unpersist)


# ---------------------------------------------------------------- piezas comunes


def _crudo(campo: str) -> str:
    return f"_crudo_{campo}"


def _alguna(condiciones: list[Column]) -> Column:
    return reduce(lambda a, b: a | b, condiciones)


def _motivo(reglas: dict[str, Column]) -> Column:
    """El primer motivo de esquemas.MOTIVOS cuya regla se cumple; nulo si ninguna. Una regla que da NULL (por ejemplo,
    comparar con un campo nulo) no se cumple: ese caso ya lo atrapa una regla anterior, como la de obligatorios.
    """
    desconocidos = set(reglas) - set(E.MOTIVOS)
    assert not desconocidos, f"motivos sin orden definido en esquemas.MOTIVOS: {desconocidos}"
    return F.coalesce(*[F.when(reglas[m], F.lit(m)) for m in E.MOTIVOS if m in reglas])


def _leer(lineas: DataFrame, entidad: str) -> DataFrame:
    """Interpreta cada línea con el esquema explícito de la entidad y normaliza sus campos.

    Para cada campo se necesitan dos datos: su valor con el tipo del contrato (`from_json`) y si la clave venía en la
    línea con un valor no nulo (`json_tuple`, que devuelve el texto tal cual). Si venía pero el valor tipado es nulo, el
    tipo o el formato no son los del contrato: `formato_invalido`. Si no venía, es un nulo: lo decide la regla de
    obligatorios. Las dos funciones recorren la línea una sola vez cada una."""
    esquema = E.CRUDO[entidad]
    campos = esquema.fieldNames()
    df = lineas.select(
        "lote_id",
        "registro",
        F.from_json("registro", esquema).alias("_p"),
        F.json_tuple("registro", *campos).alias(*[_crudo(c) for c in campos]),
    )

    timestamps = E.TIMESTAMPS.get(entidad, ())
    uuids = E.UUIDS[entidad]
    columnas, malformados = [], []
    for campo in esquema.fields:
        nombre = campo.name
        leido = F.col(f"_p.{nombre}")
        venia = F.col(_crudo(nombre)).isNotNull()
        if isinstance(campo.dataType, StringType):
            texto = F.trim(leido)
            if nombre in uuids:
                texto = F.lower(texto)
            elif nombre == "estado":
                texto = F.upper(texto)
            valor = F.when(texto != "", texto)  # "" o solo espacios cuenta como nulo
            if nombre in timestamps:
                convertido = F.try_to_timestamp(valor, F.lit(E.FORMATO_TS))
                malformados.append(venia & valor.isNotNull() & convertido.isNull())
                valor = convertido
            else:
                malformados.append(venia & leido.isNull())
        else:
            valor = leido
            malformados.append(
                venia & leido.isNull()
            )  # p. ej. version "2" (texto) o 2.5: no es un entero
        columnas.append(valor.alias(nombre))

    # get_json_object(..., '$') es nulo si la línea no es JSON válido; además debe ser un objeto, no un arreglo ni null.
    es_objeto = F.ltrim("registro").startswith("{") & F.get_json_object("registro", "$").isNotNull()
    return df.select(
        "lote_id",
        "registro",
        F.col(_crudo(E.CLAVE[entidad])).alias("_clave_cruda"),
        F.coalesce(es_objeto, F.lit(False)).alias("_es_objeto"),
        _alguna(malformados).alias("_malformado"),
        *columnas,
    )


def _reglas_comunes(entidad: str) -> dict[str, Column]:
    return {
        "json_invalido": ~F.col("_es_objeto"),
        "formato_invalido": F.col("_malformado"),
        "campo_obligatorio_nulo": _alguna([F.col(c).isNull() for c in E.OBLIGATORIOS[entidad]]),
        "uuid_invalido": _alguna(
            [F.col(c).isNotNull() & ~F.col(c).rlike(E.PATRON_UUID) for c in E.UUIDS[entidad]]
        ),
    }


def _separar(
    df: DataFrame, entidad: str, columnas_salida: list[str], materializar: bool = False
) -> Validado:
    """Las válidas y las rechazadas salen del mismo DataFrame. Sin materializar, cada una recalcula todo desde el
    texto del lote: el archivo se lee y se interpreta dos veces. Materializado (E2-12, docs/etapa2/13-optimizacion.md),
    una sola. La línea original se guarda solo en las rechazadas, las únicas que la usan: guardarla en todas costaría tanta
    memoria como el archivo entero."""
    materializado = None
    if materializar:
        registro = F.when(F.col("_motivo").isNotNull(), F.col("registro"))
        df = materializado = df.withColumn("registro", registro).persist()
    validas = df.where(F.col("_motivo").isNull()).select(*columnas_salida)
    rechazadas = df.where(F.col("_motivo").isNotNull()).select(
        "lote_id",
        F.lit(entidad).alias("entidad"),
        # La clave normalizada si se pudo leer; si no, el texto que venía; si ni eso, nula.
        F.coalesce(F.col(E.CLAVE[entidad]), F.col("_clave_cruda")).alias("clave"),
        F.col("_motivo").alias("motivo"),
        "registro",  # la línea original, sin modificar
        F.current_timestamp().alias("detectado_en"),
    )
    return Validado(validas, rechazadas, materializado)


# ---------------------------------------------------------------- dimensiones


def zonas_iana(spark: SparkSession) -> list[str]:
    """Las zonas que conoce la JVM de Spark, que es quien hace la conversión. Validar contra esta lista (y no contra la
    de Python) garantiza que from_utc_timestamp nunca recibe una zona que no sabe interpretar."""
    return sorted(spark.sparkContext._jvm.java.time.ZoneId.getAvailableZoneIds())


def validar_dimension(lineas: DataFrame, entidad: str, zonas: list[str] | None = None) -> Validado:
    """Clínicas, profesionales o servicios. `zonas` (las de `zonas_iana`) solo hace falta para clínicas."""
    assert entidad in DIMENSIONES, entidad
    df = _leer(lineas, entidad)
    reglas = _reglas_comunes(entidad)
    if entidad == "clinica":
        reglas["zona_horaria_invalida"] = ~F.col("zona_horaria").isin(*zonas)
    if entidad == "servicio":
        reglas["duracion_invalida"] = F.col("duracion_minutos") <= 0
    return _separar(
        df.withColumn("_motivo", _motivo(reglas)),
        entidad,
        E.DIMENSION_NORMALIZADA[entidad].fieldNames(),
    )


def zonas_vigentes(clinicas_validas: DataFrame) -> DataFrame:
    """(clinica_id, zona_horaria), una fila por clínica: la de la instantánea más reciente entre los lotes leídos."""
    return vigentes(clinicas_validas, "clinica_id").select("clinica_id", "zona_horaria")


# ---------------------------------------------------------------- citas


def _clave_fecha(fecha: Column) -> Column:
    return F.date_format(fecha, "yyyyMMdd").cast("int")


def _local(columna: str) -> Column:
    """El instante UTC visto en la hora de pared de la clínica. Con la sesión en UTC (sesion.py), to_date y date_format
    sobre este valor dan la fecha y el mes LOCALES."""
    return F.from_utc_timestamp(F.col(columna), F.col("zona_horaria"))


def validar_citas(lineas: DataFrame, zonas: DataFrame, materializar: bool = False) -> Validado:
    """`zonas`: (clinica_id, zona_horaria) con una fila por clínica, como la que devuelve `zonas_vigentes`.
    `materializar`: ver `_separar`.

    Normalización:
    - inicio, fin, creada_en, cancelada_en, actualizada_en: TIMESTAMP en UTC.
    - cerrada_en: cancelada_en si está CANCELADA; actualizada_en si está ATENDIDA, AUSENTE o REPROGRAMADA (la última
      modificación de una cita es su desenlace, porque una cita cerrada ya no admite cambios: trigger de la migración
      012); nula si sigue RESERVADA. También nula si está ATENDIDA, AUSENTE o REPROGRAMADA con `version = 1`: es una
      cita anterior a la 012 (o de la semilla), que nunca pasó por el trigger, así que su actualizada_en no es la fecha
      del desenlace y esa fecha es desconocida (02-estrategia-corte.md, sección 1). Una CANCELADA sí la conoce: el OLTP
      exige cancelada_en.
    - fecha_atencion, fecha_creacion, fecha_cierre y sus claves aaaammdd: en la hora local de la clínica.
    - anio_mes_atencion: mes local de la atención programada (la partición de fact_cita).
    - anticipacion_horas: inicio - creada_en, en horas (no depende de la zona: es una resta de instantes).
    - duracion_minutos: fin - inicio, en minutos enteros.
    """
    estado = F.col("estado")
    df = (
        _leer(lineas, "cita")
        .join(F.broadcast(zonas), "clinica_id", "left")
        .withColumn(
            "cerrada_en",
            F.when(estado == "CANCELADA", F.col("cancelada_en")).when(
                estado.isin(*E.ESTADOS_CERRADOS) & (F.col("version") > 1), F.col("actualizada_en")
            ),
        )
        .withColumn("fecha_atencion", F.to_date(_local("inicio")))
        .withColumn("fecha_creacion", F.to_date(_local("creada_en")))
        .withColumn("fecha_cierre", F.to_date(_local("cerrada_en")))
        .withColumn("fecha_atencion_key", _clave_fecha(F.col("fecha_atencion")))
        .withColumn("fecha_creacion_key", _clave_fecha(F.col("fecha_creacion")))
        .withColumn("fecha_cierre_key", F.coalesce(_clave_fecha(F.col("fecha_cierre")), F.lit(-1)))
        .withColumn("anio_mes_atencion", F.date_format(F.col("fecha_atencion"), "yyyy-MM"))
        .withColumn(
            "anticipacion_horas",
            (F.unix_micros(F.col("inicio")) - F.unix_micros(F.col("creada_en")))
            / F.lit(3_600_000_000.0),
        )
        .withColumn(
            "duracion_minutos",
            (
                (F.unix_micros(F.col("fin")) - F.unix_micros(F.col("inicio"))) / F.lit(60_000_000)
            ).cast("int"),
        )
    )

    fuera_de_rango = _alguna(
        [
            (F.col(c) < F.lit(E.FECHA_MIN)) | (F.col(c) > F.lit(E.FECHA_MAX))
            for c in ("fecha_atencion", "fecha_creacion", "fecha_cierre")
        ]
    )
    reglas = _reglas_comunes("cita") | {
        "estado_desconocido": ~estado.isin(*E.ESTADOS),
        "version_invalida": F.col("version") < 1,
        "fin_antes_de_inicio": F.col("fin") <= F.col("inicio"),
        "cancelacion_inconsistente": (estado == "CANCELADA") != F.col("cancelada_en").isNotNull(),
        "cita_origen_invalida": F.col("cita_origen_id") == F.col("cita_id"),
        "zona_horaria_desconocida": F.col("zona_horaria").isNull(),
        "fecha_fuera_de_rango": fuera_de_rango,
    }
    return _separar(
        df.withColumn("_motivo", _motivo(reglas)),
        "cita",
        E.CITA_NORMALIZADA.fieldNames(),
        materializar,
    )


# ---------------------------------------------------------------- todo junto


def preparar(lectura: Lectura, materializar: bool = False) -> Preparado:
    """Valida y normaliza las cuatro entidades de los lotes leídos. Las citas toman la zona horaria de las clínicas
    VÁLIDAS de esos mismos lotes: si su clínica no llegó o vino con una zona inválida, van a cuarentena con
    `zona_horaria_desconocida` en lugar de calcularse con una zona inventada.

    `materializar` guarda en caché las citas validadas (`_separar`); entonces quien llama tiene que liberar
    `Preparado.materializados` al terminar. Las dimensiones son pocas filas: no vale la pena."""
    spark = lectura.lineas["cita"].sparkSession
    dims = {
        e: validar_dimension(lectura.lineas[e], e, zonas_iana(spark) if e == "clinica" else None)
        for e in DIMENSIONES
    }
    citas = validar_citas(
        lectura.lineas["cita"], zonas_vigentes(dims["clinica"].validas), materializar
    )
    cuarentena = reduce(
        DataFrame.unionByName, [citas.rechazadas] + [d.rechazadas for d in dims.values()]
    )
    return Preparado(
        citas.validas,
        dims["clinica"].validas,
        dims["profesional"].validas,
        dims["servicio"].validas,
        cuarentena,
        [citas.materializado] if citas.materializado is not None else [],
    )
