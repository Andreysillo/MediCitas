# Contrato 2: tablas del warehouse (E2-7, E2-8)

Es lo que **produce el ETL de Spark** y **consumen Spark SQL y Superset**: el modelo dimensional y su forma física
(nombres, tipos, particiones y rutas). Un cambio aquí se acuerda entre ambos, porque rompe consultas, datasets y
gráficos.

**El modelo: una estrella con un hecho por cita.**

```mermaid
erDiagram
    dim_clinica ||--o{ fact_cita : "clinica_key"
    dim_profesional ||--o{ fact_cita : "profesional_key"
    dim_servicio ||--o{ fact_cita : "servicio_key"
    dim_fecha ||--o{ fact_cita : "creación"
    dim_fecha ||--o{ fact_cita : "atención programada"
    dim_fecha ||--o{ fact_cita : "cierre"
    fact_cita {
        string clinica_id PK "con cita_id: una fila por cita"
        string cita_id PK
        string estado "degenerada, más una bandera 0/1 por estado"
        double anticipacion_horas "medida del indicador d)"
        int version_aplicada "impide retrocesos"
        string anio_mes_atencion "partición, hora local"
    }
    dim_clinica {
        int clinica_key PK
        string clinica_id "clave de negocio"
        string zona_horaria
    }
    dim_profesional {
        int profesional_key PK
        string profesional_id "clave de negocio"
        string especialidad
        boolean es_inferido
    }
    dim_servicio {
        int servicio_key PK
        string servicio_id "clave de negocio"
        int duracion_minutos
        boolean es_inferido
    }
    dim_fecha {
        int fecha_key PK "aaaammdd; -1 = no aplica"
        date fecha
        string anio_mes
    }
```

- **Granularidad:** una fila por cita, `(clinica_id, cita_id)`, como snapshot acumulativo de su ciclo de vida. Una
  versión nueva actualiza la fila, nunca agrega otra: así se distingue la cita de las versiones que la modifican (E2-7).
- **`dim_fecha` con tres roles** (creación, atención programada y cierre), en la hora local de la clínica.
- **Sin dimensión de paciente:** ningún indicador la necesita, y E2-10 prohíbe copiar datos de pacientes.
- **Dimensiones SCD tipo 1** con claves sustitutas estables (sección 2). Lo que se pierde al sobrescribir está en
  [07](07-transformacion.md), sección 8.
- Las columnas completas de cada tabla, con su descripción, están en las secciones 2 a 4.

## 1. Catálogo y rutas

- Base de datos en Hive Metastore: **`medicitas_dw`**.
- Archivos: Parquet bajo `/data/warehouse/medicitas_dw.db/<tabla>/`, en el mismo volumen persistente que ven los jobs,
  el Thrift Server y el metastore.
- Todas las tablas son **externas** (`LOCATION` explícito): borrar una tabla del catálogo no borra sus archivos.
- Sesión de Spark con `spark.sql.session.timeZone = UTC`. Los `TIMESTAMP` guardan instantes en UTC; lo que depende de la
  hora local de la clínica (fechas y mes de partición) ya viene calculado por el ETL.

```
/data/warehouse/
  medicitas_dw.db/
    dim_fecha/  dim_clinica/  dim_profesional/  dim_servicio/
    fact_cita/
      anio_mes_atencion=2026-11/
      anio_mes_atencion=2026-12/
    etl_lote/  etl_cuarentena/  etl_publicacion/  etl_ultima_carga/
  _staging/<lote_id>/        particiones preparadas, aún no visibles
  _respaldo/<lote_id>/       particiones reemplazadas, para revertir
```

`_staging` y `_respaldo` no están en el catálogo: ninguna consulta los ve.

**Registro en Hive Metastore.** El DDL que se ejecuta es
[analitica/spark/ddl/medicitas_dw.sql](../../analitica/spark/ddl/medicitas_dw.sql), con la descripción de cada columna
(también se ve con `DESCRIBE medicitas_dw.<tabla>`). Los bloques SQL de este documento son los mismos, para leerlos junto
a su explicación. Cada publicación crea lo que falte, y también se puede hacer a mano:

```bash
docker compose exec airflow-scheduler python -m etl registrar
```

No toca los archivos: en una instalación nueva deja las tablas vacías, y si se pierde el catálogo lo rehace a partir de los
Parquet, con sus particiones.

**Consultarlas desde una sesión nueva** (E2-7, CA1). Las tablas están en el catálogo, no en vistas temporales, así que basta
con su nombre. Comprobado el 2026-12-04 con los lotes de control: después de
`docker compose restart hive-metastore spark-thrift`, una sesión nueva ve las 9 tablas, las 2 particiones y las 18 citas.
La prueba automática es [test_catalogo.py](../../analitica/etl/tests/test_catalogo.py), que registra en un proceso, consulta
en otro y compara el DDL con el esquema que escribe el ETL.

## 2. Dimensiones

Se reconstruyen completas en cada carga (son pocas filas), pero **cada clave de negocio conserva su clave sustituta**:
el ETL une la instantánea del lote con la dimensión vigente por clave de negocio, reutiliza la clave existente y a las
nuevas les asigna el máximo actual más `row_number()`. SCD tipo 1: los atributos se sobrescriben.

`lote_id` guarda qué instantánea fijó los atributos de cada fila. Un lote solo los sobrescribe si es igual o más
reciente: así reprocesar un periodo viejo no devuelve una dimensión a atributos que ya cambiaron
([07-transformacion.md](07-transformacion.md), sección 8). Una clave que la instantánea ya no trae se conserva.

La fila `-1` de cada dimensión representa "Desconocido / No aplica" y existe desde la primera carga: clave de negocio y
`clinica_id` nulos, textos en `'Desconocido'`. En `dim_fecha`, la fila `-1` tiene la fecha nula y los textos en
`'No aplica'`.

```sql
CREATE DATABASE IF NOT EXISTS medicitas_dw LOCATION '/data/warehouse/medicitas_dw.db';

CREATE TABLE IF NOT EXISTS medicitas_dw.dim_fecha (
    fecha_key         INT      COMMENT 'aaaammdd; -1 = no aplica',
    fecha             DATE,
    anio              INT,
    trimestre         INT,
    mes               INT,
    nombre_mes        STRING,
    anio_mes          STRING   COMMENT 'yyyy-MM, igual a anio_mes_atencion',
    semana_iso        INT,
    dia_semana        INT      COMMENT '1 lunes ... 7 domingo',
    nombre_dia        STRING,
    es_fin_de_semana  BOOLEAN
) USING PARQUET LOCATION '/data/warehouse/medicitas_dw.db/dim_fecha';

CREATE TABLE IF NOT EXISTS medicitas_dw.dim_clinica (
    clinica_key    INT,
    clinica_id     STRING   COMMENT 'clave de negocio',
    nombre         STRING,
    identificador  STRING,
    zona_horaria   STRING,
    es_inferido    BOOLEAN,
    lote_id        STRING   COMMENT 'instantánea que fijó los atributos; nulo en -1 e inferidos'
) USING PARQUET LOCATION '/data/warehouse/medicitas_dw.db/dim_clinica';

CREATE TABLE IF NOT EXISTS medicitas_dw.dim_profesional (
    profesional_key  INT,
    profesional_id   STRING   COMMENT 'clave de negocio',
    clinica_id       STRING,
    nombre           STRING,
    especialidad     STRING,
    activo           BOOLEAN,
    es_inferido      BOOLEAN,
    lote_id          STRING   COMMENT 'instantánea que fijó los atributos; nulo en -1 e inferidos'
) USING PARQUET LOCATION '/data/warehouse/medicitas_dw.db/dim_profesional';

CREATE TABLE IF NOT EXISTS medicitas_dw.dim_servicio (
    servicio_key      INT,
    servicio_id       STRING   COMMENT 'clave de negocio',
    clinica_id        STRING,
    nombre            STRING,
    especialidad      STRING,
    duracion_minutos  INT,
    activo            BOOLEAN,
    es_inferido       BOOLEAN,
    lote_id           STRING   COMMENT 'instantánea que fijó los atributos; nulo en -1 e inferidos'
) USING PARQUET LOCATION '/data/warehouse/medicitas_dw.db/dim_servicio';
```

- `dim_fecha` se genera una vez para un rango fijo, de 2024-01-01 a 2028-12-31 (`esquemas.FECHA_MIN` y
  `FECHA_MAX`), no a partir de los lotes. Si una cita cae fuera del rango, va a cuarentena con motivo
  `fecha_fuera_de_rango`.
- **Miembro inferido:** si una cita referencia un profesional o un servicio que no está en la dimensión ni en la
  instantánea del lote, el ETL crea su fila con la clave de negocio, `nombre = 'Pendiente'`, el resto de atributos en
  `'Pendiente'` o `null` y `es_inferido = true`. Cuando la instantánea lo trae, se sobrescribe con la misma clave
  sustituta y `es_inferido = false`.
- **Clínica desconocida: cuarentena, no miembro inferido**, porque sin su zona horaria no hay fecha local ni partición
  (motivo `zona_horaria_desconocida`; el porqué en [07](07-transformacion.md), sección 5). `dim_clinica.es_inferido`
  existe por simetría y siempre es `false`.

## 3. Hecho

```sql
CREATE TABLE IF NOT EXISTS medicitas_dw.fact_cita (
    cita_id                STRING     COMMENT 'clave de negocio, con clinica_id',
    clinica_id             STRING     COMMENT 'clave de negocio; columna de RLS en Superset',
    clinica_key            INT,
    profesional_key        INT,
    servicio_key           INT,
    fecha_creacion_key     INT        COMMENT 'dim_fecha, rol creación, hora local',
    fecha_atencion_key     INT        COMMENT 'dim_fecha, rol atención programada, hora local',
    fecha_cierre_key       INT        COMMENT 'dim_fecha, rol cierre; -1 si sigue RESERVADA',
    estado                 STRING     COMMENT 'degenerada',
    cita_origen_id         STRING     COMMENT 'cita que esta reprograma',
    cita_sucesora_id       STRING     COMMENT 'cita que reprograma a esta; la calcula el ETL',
    es_reservada           INT,
    es_atendida            INT,
    es_ausente             INT,
    es_cancelada           INT,
    es_reprogramada        INT,
    es_por_reprogramacion  INT        COMMENT '1 si cita_origen_id no es nulo',
    anticipacion_horas     DOUBLE     COMMENT '(inicio_programado - creada_en) en horas',
    duracion_minutos       INT        COMMENT '(fin - inicio) en minutos',
    creada_en              TIMESTAMP  COMMENT 'UTC',
    inicio_programado      TIMESTAMP  COMMENT 'UTC',
    cerrada_en             TIMESTAMP  COMMENT 'UTC; cancelada_en o actualizada_en del desenlace',
    version_aplicada       INT        COMMENT 'impide retrocesos',
    lote_id                STRING     COMMENT 'último lote que modificó la fila',
    cargado_en             TIMESTAMP,
    anio_mes_atencion      STRING     COMMENT 'yyyy-MM en hora local de la clínica'
) USING PARQUET
PARTITIONED BY (anio_mes_atencion)
LOCATION '/data/warehouse/medicitas_dw.db/fact_cita';
```

- En una tabla Parquet de Spark la columna de partición va **al final** del esquema.
- **Granularidad:** una fila por `(clinica_id, cita_id)`. Una versión nueva reemplaza la fila; nunca agrega otra.
- **Las banderas** valen 1 solo para el estado actual: exactamente una de `es_reservada`, `es_atendida`, `es_ausente`,
  `es_cancelada` y `es_reprogramada` es 1 en cada fila.
- **Partición:** mes de atención programada en la hora local de la clínica. `inicio` es inmutable (trigger 007), pero
  la zona de la clínica se puede editar: una versión nueva de una cita se calcula con la zona vigente y puede caer en
  otro mes. Por eso, al aplicar un lote, el ETL reconstruye la partición nueva **y** la anterior de cada cita que
  cambia, como exige E2-8. Una partición que queda sin citas se retira
  ([07-transformacion.md](07-transformacion.md), sección 9).
- **`cita_sucesora_id`** se calcula de `cita_origen_id`. Si una sucesora llega después que su original, la partición
  de la original también se reconstruye, aunque la original no venga en el lote.

## 4. Tablas de control

```sql
CREATE TABLE IF NOT EXISTS medicitas_dw.etl_lote (
    lote_id               STRING,
    tipo                  STRING     COMMENT 'INICIAL o INCREMENTAL',
    ventana_desde         TIMESTAMP,
    corte                 TIMESTAMP,
    registros_leidos      INT,
    registros_validos     INT,
    registros_rechazados  INT,
    registros_aplicados   INT,
    estado_aplicacion     STRING     COMMENT 'PENDIENTE, APLICADO o FALLIDO',
    dag_run_id            STRING,
    iniciado_en           TIMESTAMP,
    terminado_en          TIMESTAMP
) USING PARQUET LOCATION '/data/warehouse/medicitas_dw.db/etl_lote';

CREATE TABLE IF NOT EXISTS medicitas_dw.etl_cuarentena (
    lote_id       STRING,
    entidad       STRING     COMMENT 'cita, clinica, profesional o servicio',
    clave         STRING     COMMENT 'clave de negocio, si se pudo leer',
    motivo        STRING     COMMENT 'por ejemplo campo_obligatorio_nulo, estado_desconocido, fin_antes_de_inicio',
    registro      STRING     COMMENT 'la línea original del lote, sin modificar',
    detectado_en  TIMESTAMP
) USING PARQUET LOCATION '/data/warehouse/medicitas_dw.db/etl_cuarentena';

CREATE TABLE IF NOT EXISTS medicitas_dw.etl_publicacion (
    lote_id         STRING,
    particion       STRING     COMMENT 'anio_mes_atencion=yyyy-MM',
    estado          STRING     COMMENT 'PREPARADA, PUBLICADA o REVERTIDA',
    actualizado_en  TIMESTAMP
) USING PARQUET LOCATION '/data/warehouse/medicitas_dw.db/etl_publicacion';

CREATE TABLE IF NOT EXISTS medicitas_dw.etl_ultima_carga (
    ultimo_lote_id  STRING,
    completada_en   TIMESTAMP,
    estado_capa     STRING     COMMENT 'DISPONIBLE o PUBLICANDO'
) USING PARQUET LOCATION '/data/warehouse/medicitas_dw.db/etl_ultima_carga';
```

- `etl_lote` es el estado de **aplicación**, separado del punto de control de extracción
  ([02-estrategia-corte.md](02-estrategia-corte.md), sección 4).
- `etl_ultima_carga` tiene una sola fila. Superset la muestra como "última carga completada", y mientras `estado_capa`
  sea `PUBLICANDO` los datasets no devuelven resultados (el protocolo de publicación se documenta aparte).
- `etl_cuarentena` no guarda datos de pacientes porque el lote nunca los trae ([01-contrato-lote-crudo.md](01-contrato-lote-crudo.md)).

## 5. Validaciones de integridad que hace el ETL

El catálogo no impone restricciones, así que el ETL las comprueba antes de publicar (E2-7). Si alguna falla, la
publicación no ocurre y la tarea de validación del DAG queda en error.

| Validación | Qué se comprueba |
|---|---|
| Unicidad del hecho | No hay dos filas con el mismo `(clinica_id, cita_id)` |
| Unicidad de dimensiones | Una sola fila por clave de negocio y una por clave sustituta |
| Integridad referencial | Toda clave del hecho existe en su dimensión (incluidas `-1` e inferidas) |
| Obligatorios | Claves, `estado`, `inicio_programado`, `creada_en` y `anio_mes_atencion` no son nulos |
| Banderas | Exactamente una bandera de estado vale 1 por fila |
| Conservación | Cada partición reconstruida conserva todas las citas que tenía antes, salvo las que se mudaron a otra partición del mismo staging: puede ganar filas, y solo pierde citas que cambiaron de mes. Una cita ajena al lote nunca desaparece |
