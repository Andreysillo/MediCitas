"""Dimensiones con claves sustitutas estables (SCD tipo 1) y política de dimensiones faltantes (E2-7, contrato 2).

Clínica, profesional y servicio son pequeñas: se reconstruyen COMPLETAS en cada ejecución, en el staging. Lo que no
puede cambiar al reconstruir es la clave sustituta de cada clave de negocio, porque los hechos ya publicados apuntan a
ella:

    publicada (lo visible)  ⟗  candidatos por clave de negocio
                                 = instantánea vigente de los lotes (la del lote más reciente)
                                 ∪ miembros inferidos (referenciados por una cita, sin fila en ninguna de las dos)

    - clave que ya existía   → conserva su clave sustituta; atributos nuevos si la instantánea es igual o más reciente
                               que la que los fijó (SCD 1: se sobrescriben, sin historia)
    - clave que no existía   → máximo actual + row_number() en orden de clave de negocio
    - clave que la instantánea ya no trae → se conserva tal cual (un hecho publicado puede apuntarle)
    - fila -1 "Desconocido"  → siempre presente

`lote_id` de cada fila guarda qué instantánea fijó sus atributos: así reprocesar un lote VIEJO (por ejemplo, un periodo
con `desde`/`hasta`) no devuelve una dimensión a atributos que ya cambiaron. Un miembro inferido tiene `lote_id` nulo:
cualquier instantánea que lo traiga lo completa, con la misma clave sustituta y `es_inferido = false`.

`dim_fecha` no depende de los lotes: se genera para el rango fijo de esquemas.FECHA_MIN a FECHA_MAX y solo se prepara si
todavía no está publicada.

Lo que se pierde con SCD 1: un hecho siempre muestra los atributos ACTUALES de su profesional o servicio. Si un
profesional cambia de especialidad, sus citas anteriores aparecen con la especialidad nueva (07-transformacion.md).
"""

from pathlib import Path

from pyspark.sql import Column, DataFrame, SparkSession, Window
from pyspark.sql import functions as F
from pyspark.sql.types import StringType

from etl import esquemas as E
from etl import rutas
from etl.versiones import vigentes

TABLAS = {"clinica": "dim_clinica", "profesional": "dim_profesional", "servicio": "dim_servicio"}
TABLA_FECHA = "dim_fecha"

MESES = (
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
)
DIAS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
NO_APLICA = "No aplica"


def clave_sustituta(entidad: str) -> str:
    return f"{entidad}_key"


def _atributos(entidad: str) -> list[str]:
    """Las columnas descriptivas: todo menos las dos claves y las de control."""
    fuera = {clave_sustituta(entidad), E.CLAVE[entidad], "es_inferido", "lote_id"}
    return [c for c in E.DIM[entidad].fieldNames() if c not in fuera]


def _constante(entidad: str, valores: dict) -> list[Column]:
    """Las columnas de una fila fija (-1 o inferida): lo que esté en `valores`; los demás textos, el texto por defecto
    (`valores['_texto']`); el resto, nulo con su tipo."""
    columnas = []
    for campo in E.DIM[entidad].fields:
        if campo.name in valores:
            valor = valores[campo.name]
            columnas.append(
                (valor if isinstance(valor, Column) else F.lit(valor))
                .cast(campo.dataType)
                .alias(campo.name)
            )
        elif isinstance(campo.dataType, StringType):
            columnas.append(F.lit(valores["_texto"]).alias(campo.name))
        else:
            columnas.append(F.lit(None).cast(campo.dataType).alias(campo.name))
    return columnas


def fila_desconocida(spark: SparkSession, entidad: str) -> DataFrame:
    """La fila -1 "Desconocido / No aplica". Sin clave de negocio ni clínica: no pertenece a ninguna, así que ninguna
    regla de seguridad por clínica la expone como propia."""
    return spark.range(1).select(
        *_constante(
            entidad,
            {
                clave_sustituta(entidad): -1,
                E.CLAVE[entidad]: None,
                "clinica_id": None,
                "es_inferido": False,
                "lote_id": None,
                "_texto": E.DESCONOCIDO,
            },
        )
    )


def publicada(spark: SparkSession, data_root: Path, entidad: str) -> DataFrame:
    ruta = rutas.tabla(data_root, TABLAS[entidad])
    if not rutas.tiene_datos(ruta):
        return spark.createDataFrame([], E.DIM[entidad])
    return spark.read.schema(E.DIM[entidad]).parquet(str(ruta))


def _inferidos(entidad: str, referencias: DataFrame, conocidas: DataFrame) -> DataFrame:
    """Un miembro por cada clave referenciada que no está ni publicada ni en la instantánea. La clínica sale de la cita
    que lo referencia (si hubiera varias, la menor: el resultado no depende del orden de lectura).
    """
    clave = E.CLAVE[entidad]
    faltantes = (
        referencias.groupBy(clave)
        .agg(F.min("clinica_id").alias("_clinica"))
        .join(conocidas, clave, "left_anti")
    )
    return faltantes.select(
        *_constante(
            entidad,
            {
                clave_sustituta(entidad): None,
                clave: F.col(clave),
                "clinica_id": F.col("_clinica"),
                "es_inferido": True,
                "lote_id": None,
                "_texto": E.PENDIENTE,
            },
        )
    )


def construir(
    entidad: str, anterior: DataFrame, instantanea: DataFrame, referencias: DataFrame | None = None
) -> DataFrame:
    """La dimensión completa nueva (esquemas.DIM[entidad]).

    - `anterior`: la dimensión publicada (con su fila -1, si existe).
    - `instantanea`: las filas válidas de los lotes (calidad.Preparado.clinicas, ...), con su `lote_id`.
    - `referencias`: (clave de negocio, clinica_id) que usan las citas que van a cambiar el hecho; las que no existan
      se crean como miembro inferido. Para clínicas es None: una cita sin clínica conocida ya fue a cuarentena.
    """
    clave, sk = E.CLAVE[entidad], clave_sustituta(entidad)
    copiadas = _atributos(entidad) + ["es_inferido", "lote_id"]
    spark = instantanea.sparkSession

    previa = anterior.where(F.col(sk) != -1)
    candidatos = vigentes(instantanea, clave).select(
        *[
            (
                F.lit(None).cast("int").alias(sk)
                if c == sk
                else F.lit(False).alias(c) if c == "es_inferido" else F.col(c)
            )
            for c in E.DIM[entidad].fieldNames()
        ]
    )
    if referencias is not None:
        conocidas = previa.select(clave).unionByName(candidatos.select(clave))
        candidatos = candidatos.unionByName(_inferidos(entidad, referencias, conocidas))

    unidas = previa.select(sk, clave, *[F.col(c).alias(f"_pre_{c}") for c in copiadas]).join(
        candidatos.select(clave, *[F.col(c).alias(f"_can_{c}") for c in copiadas]),
        clave,
        "full_outer",
    )

    # El candidato reemplaza los atributos si la clave es nueva, si la fila publicada es un miembro inferido (lote_id
    # nulo) o si su instantánea es igual o más reciente que la que fijó los atributos publicados. Los nombres de lote
    # ordenan por corte (contrato 1), así que se comparan como texto.
    hay_candidato = F.col("_can_es_inferido").isNotNull()
    usar_candidato = hay_candidato & (
        F.col(sk).isNull()
        | F.col("_pre_lote_id").isNull()
        | (F.col("_can_lote_id") >= F.col("_pre_lote_id"))
    )
    fusion = unidas.select(
        sk,
        clave,
        *[
            F.when(usar_candidato, F.col(f"_can_{c}")).otherwise(F.col(f"_pre_{c}")).alias(c)
            for c in copiadas
        ],
    )

    # Claves nuevas: después de la mayor que ya existe, en orden de clave de negocio (determinista). Son pocas filas: la
    # ventana sin partición junta todo en una tarea a propósito, para numerar sin huecos ni choques.
    # El máximo se calcula dentro de la misma consulta (una fila, cruzada), sin un viaje aparte al driver.
    maximo = previa.agg(F.coalesce(F.max(sk), F.lit(0)).alias("_maximo"))
    con_clave = fusion.where(F.col(sk).isNotNull())
    sin_clave = (
        fusion.where(F.col(sk).isNull())
        .crossJoin(maximo)
        .withColumn(sk, (F.col("_maximo") + F.row_number().over(Window.orderBy(clave))).cast("int"))
        .drop("_maximo")
    )

    return (
        con_clave.unionByName(sin_clave)
        .unionByName(fila_desconocida(spark, entidad))
        .select(*E.DIM[entidad].fieldNames())
    )


def construir_fecha(spark: SparkSession) -> DataFrame:
    """dim_fecha para el rango fijo, más la fila -1 ("No aplica": la fecha de cierre de una cita que no ha cerrado)."""
    dias = spark.sql(
        f"SELECT explode(sequence(DATE'{E.FECHA_MIN}', DATE'{E.FECHA_MAX}', INTERVAL 1 DAY)) AS fecha"
    )
    # dayofweek da 1 = domingo ... 7 = sábado; el contrato pide 1 = lunes ... 7 = domingo.
    dia_semana = ((F.dayofweek("fecha") + 5) % 7) + 1
    fechas = dias.select(
        F.date_format("fecha", "yyyyMMdd").cast("int").alias("fecha_key"),
        "fecha",
        F.year("fecha").alias("anio"),
        F.quarter("fecha").alias("trimestre"),
        F.month("fecha").alias("mes"),
        # Nombres desde una lista fija, no desde el locale de la JVM: el resultado no depende de la máquina.
        F.element_at(F.array(*[F.lit(m) for m in MESES]), F.month("fecha")).alias("nombre_mes"),
        F.date_format("fecha", "yyyy-MM").alias("anio_mes"),
        F.weekofyear("fecha").alias("semana_iso"),  # ISO 8601: semanas de lunes a domingo
        dia_semana.alias("dia_semana"),
        F.element_at(F.array(*[F.lit(d) for d in DIAS]), dia_semana).alias("nombre_dia"),
        (dia_semana >= 6).alias("es_fin_de_semana"),
    )
    no_aplica = spark.range(1).select(
        *[
            (
                F.lit(-1).cast("int").alias(c.name)
                if c.name == "fecha_key"
                else (
                    F.lit(NO_APLICA).alias(c.name)
                    if isinstance(c.dataType, StringType)
                    else F.lit(None).cast(c.dataType).alias(c.name)
                )
            )
            for c in E.DIM_FECHA.fields
        ]
    )
    return fechas.unionByName(no_aplica).select(*E.DIM_FECHA.fieldNames())


def preparar(
    spark: SparkSession,
    data_root: Path,
    instantaneas: dict[str, DataFrame],
    cambios: DataFrame,
    staging: Path,
) -> dict[str, dict]:
    """Escribe en el staging las dimensiones completas nuevas (y dim_fecha si aún no está publicada). Devuelve, por
    tabla, cuántas filas tiene y cuántas son miembros inferidos."""
    referencias = {
        "clinica": None,
        "profesional": cambios.select("profesional_id", "clinica_id"),
        "servicio": cambios.select("servicio_id", "clinica_id"),
    }
    resumen = {}
    for entidad, tabla in TABLAS.items():
        nueva = construir(
            entidad,
            publicada(spark, data_root, entidad),
            instantaneas[entidad],
            referencias[entidad],
        )
        destino = staging / tabla
        # Un solo archivo por dimensión: son pocas filas.
        nueva.coalesce(1).write.mode("overwrite").parquet(str(destino))
        # Conteos de lo que quedó escrito (no de lo calculado), en una sola pasada.
        conteo = (
            spark.read.schema(E.DIM[entidad])
            .parquet(str(destino))
            .agg(
                F.count(F.lit(1)).alias("filas"),
                F.coalesce(F.sum(F.col("es_inferido").cast("int")), F.lit(0)).alias("inferidas"),
            )
            .first()
        )
        resumen[tabla] = {"filas": conteo.filas, "inferidas": conteo.inferidas}

    if not rutas.tiene_datos(rutas.tabla(data_root, TABLA_FECHA)):
        construir_fecha(spark).coalesce(1).write.mode("overwrite").parquet(
            str(staging / TABLA_FECHA)
        )
        resumen[TABLA_FECHA] = {
            "filas": spark.read.parquet(str(staging / TABLA_FECHA)).count(),
            "inferidas": 0,
        }
    return resumen
