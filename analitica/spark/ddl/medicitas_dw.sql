-- DDL del warehouse (E2-7, docs/etapa2/03-contrato-warehouse.md). Lo ejecuta el ETL: python -m etl registrar, y tambien
-- cada publicacion. Repetirlo no cambia nada.
-- Las tablas son externas (LOCATION explicito): borrar una del catalogo no borra sus archivos Parquet.
-- ${warehouse} es la carpeta de la base, /data/warehouse/medicitas_dw.db

CREATE DATABASE IF NOT EXISTS medicitas_dw COMMENT 'Warehouse analítico de MediCitas' LOCATION '${warehouse}';

CREATE TABLE IF NOT EXISTS medicitas_dw.dim_fecha (
    fecha_key         INT      COMMENT 'aaaammdd (-1 = no aplica)',
    fecha             DATE,
    anio              INT,
    trimestre         INT,
    mes               INT,
    nombre_mes        STRING,
    anio_mes          STRING   COMMENT 'yyyy-MM, igual a fact_cita.anio_mes_atencion',
    semana_iso        INT,
    dia_semana        INT      COMMENT '1 lunes ... 7 domingo',
    nombre_dia        STRING,
    es_fin_de_semana  BOOLEAN
) USING PARQUET COMMENT 'Calendario, una fila por día' LOCATION '${warehouse}/dim_fecha';

CREATE TABLE IF NOT EXISTS medicitas_dw.dim_clinica (
    clinica_key    INT      COMMENT 'clave sustituta (-1 = desconocida)',
    clinica_id     STRING   COMMENT 'clave de origen',
    nombre         STRING,
    identificador  STRING   COMMENT 'nombre corto, el de las cuentas de Superset',
    zona_horaria   STRING   COMMENT 'IANA, define la fecha local de sus citas',
    es_inferido    BOOLEAN  COMMENT 'siempre false: una clínica no se infiere',
    lote_id        STRING   COMMENT 'lote que fijó los atributos'
) USING PARQUET COMMENT 'Clínicas, SCD tipo 1' LOCATION '${warehouse}/dim_clinica';

CREATE TABLE IF NOT EXISTS medicitas_dw.dim_profesional (
    profesional_key  INT      COMMENT 'clave sustituta (-1 = desconocido)',
    profesional_id   STRING   COMMENT 'clave de origen',
    clinica_id       STRING,
    nombre           STRING,
    especialidad     STRING,
    activo           BOOLEAN,
    es_inferido      BOOLEAN  COMMENT 'true si una cita lo menciona y todavía no llegó',
    lote_id          STRING   COMMENT 'lote que fijó los atributos (nulo si es inferido)'
) USING PARQUET COMMENT 'Profesionales, SCD tipo 1' LOCATION '${warehouse}/dim_profesional';

CREATE TABLE IF NOT EXISTS medicitas_dw.dim_servicio (
    servicio_key      INT      COMMENT 'clave sustituta (-1 = desconocido)',
    servicio_id       STRING   COMMENT 'clave de origen',
    clinica_id        STRING,
    nombre            STRING,
    especialidad      STRING,
    duracion_minutos  INT,
    activo            BOOLEAN,
    es_inferido       BOOLEAN  COMMENT 'true si una cita lo menciona y todavía no llegó',
    lote_id           STRING   COMMENT 'lote que fijó los atributos (nulo si es inferido)'
) USING PARQUET COMMENT 'Servicios, SCD tipo 1' LOCATION '${warehouse}/dim_servicio';

CREATE TABLE IF NOT EXISTS medicitas_dw.fact_cita (
    cita_id                STRING     COMMENT 'clave de origen, junto con clinica_id',
    clinica_id             STRING     COMMENT 'clave de origen',
    clinica_key            INT        COMMENT 'dim_clinica',
    profesional_key        INT        COMMENT 'dim_profesional',
    servicio_key           INT        COMMENT 'dim_servicio',
    fecha_creacion_key     INT        COMMENT 'dim_fecha, rol creación, hora local',
    fecha_atencion_key     INT        COMMENT 'dim_fecha, rol atención programada, hora local',
    fecha_cierre_key       INT        COMMENT 'dim_fecha, rol cierre (-1 si no ha cerrado o no se conoce)',
    estado                 STRING     COMMENT 'RESERVADA, ATENDIDA, AUSENTE, CANCELADA o REPROGRAMADA',
    cita_origen_id         STRING     COMMENT 'cita que esta reprograma',
    cita_sucesora_id       STRING     COMMENT 'cita que reprograma a esta',
    es_reservada           INT        COMMENT '1 o 0, exactamente una bandera de estado vale 1',
    es_atendida            INT,
    es_ausente             INT,
    es_cancelada           INT,
    es_reprogramada        INT,
    es_por_reprogramacion  INT        COMMENT '1 si nació de reprogramar otra',
    anticipacion_horas     DOUBLE     COMMENT 'atención programada menos creación',
    duracion_minutos       INT,
    creada_en              TIMESTAMP  COMMENT 'UTC',
    inicio_programado      TIMESTAMP  COMMENT 'UTC',
    cerrada_en             TIMESTAMP  COMMENT 'UTC',
    version_aplicada       INT        COMMENT 'versión del OLTP, impide retrocesos',
    lote_id                STRING     COMMENT 'último lote que modificó la fila',
    cargado_en             TIMESTAMP  COMMENT 'UTC',
    anio_mes_atencion      STRING     COMMENT 'partición: mes de atención en hora local de la clínica, yyyy-MM'
) USING PARQUET PARTITIONED BY (anio_mes_atencion)
COMMENT 'Una fila por cita de una clínica, con su estado más reciente' LOCATION '${warehouse}/fact_cita';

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
) USING PARQUET COMMENT 'Aplicación de cada lote al warehouse' LOCATION '${warehouse}/etl_lote';

CREATE TABLE IF NOT EXISTS medicitas_dw.etl_cuarentena (
    lote_id       STRING,
    entidad       STRING     COMMENT 'cita, clinica, profesional o servicio',
    clave         STRING     COMMENT 'clave de origen, si se pudo leer',
    motivo        STRING,
    registro      STRING     COMMENT 'la línea original del lote, sin modificar',
    detectado_en  TIMESTAMP
) USING PARQUET COMMENT 'Registros rechazados, con su motivo' LOCATION '${warehouse}/etl_cuarentena';

CREATE TABLE IF NOT EXISTS medicitas_dw.etl_publicacion (
    lote_id         STRING,
    particion       STRING     COMMENT 'anio_mes_atencion=yyyy-MM',
    estado          STRING     COMMENT 'PREPARADA, PUBLICADA o REVERTIDA',
    actualizado_en  TIMESTAMP
) USING PARQUET COMMENT 'Particiones publicadas por cada lote' LOCATION '${warehouse}/etl_publicacion';

CREATE TABLE IF NOT EXISTS medicitas_dw.etl_ultima_carga (
    ultimo_lote_id  STRING,
    completada_en   TIMESTAMP,
    estado_capa     STRING     COMMENT 'DISPONIBLE o PUBLICANDO (consultas bloqueadas)'
) USING PARQUET COMMENT 'Una sola fila: la última carga completa' LOCATION '${warehouse}/etl_ultima_carga';
