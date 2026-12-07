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

**Medidas del hecho.** Las banderas hacen que los indicadores sean sumas, y que "sin datos" sea un denominador cero
(`NULLIF(..., 0)`), no un cero engañoso ([11](11-indicadores.md)).

| Medida | Qué es | Cómo se agrega | Indicador |
|---|---|---|---|
| `es_reservada`, `es_atendida`, `es_ausente`, `es_cancelada`, `es_reprogramada` | 0 o 1; exactamente una vale 1 | Suma: citas en ese estado | a), b) y c) |
| `es_por_reprogramacion` | 0 o 1 | Suma | Contexto de a) |
| `anticipacion_horas` | Horas entre la creación y la atención programada | Promedio sin las reprogramadas | d) |
| `duracion_minutos` | Minutos entre `inicio` y `fin` | Suma o promedio | Ninguno (disponible) |
| Filas | Una por cita | `COUNT(*)` | a) |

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

**Registro en Hive Metastore.** El DDL es
[analitica/spark/ddl/medicitas_dw.sql](../../analitica/spark/ddl/medicitas_dw.sql); las secciones 2 a 4 son su
diccionario, y los comentarios de cada columna también se ven con `DESCRIBE medicitas_dw.<tabla>`. Lo ejecuta
`python -m etl registrar`, que crea lo que falte sin tocar los archivos:

- al levantar la pila, el servicio `registrar-warehouse` (antes de la primera carga las tablas existen, vacías);
- en cada publicación;
- a mano, si se pierde el catálogo: lo rehace a partir de los Parquet, con sus particiones.

```bash
docker compose exec airflow-scheduler python -m etl registrar
```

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

**`dim_clinica`**

| Columna | Tipo | Descripción |
|---|---|---|
| `clinica_key` | int | Clave sustituta; `-1` = desconocida |
| `clinica_id` | string | Clave de origen |
| `nombre` | string | Nombre de la clínica |
| `identificador` | string | Nombre corto, el de las cuentas y reglas RLS de Superset |
| `zona_horaria` | string | Zona IANA: define la fecha local de sus citas |
| `es_inferido` | boolean | Siempre `false`: una clínica no se infiere |
| `lote_id` | string | Lote cuya instantánea fijó los atributos; nulo en la fila `-1` |

**`dim_profesional`**

| Columna | Tipo | Descripción |
|---|---|---|
| `profesional_key` | int | Clave sustituta; `-1` = desconocido |
| `profesional_id` | string | Clave de origen |
| `clinica_id` | string | Su clínica |
| `nombre` | string | Nombre; `'Pendiente'` si es inferido |
| `especialidad` | string | Especialidad actual (SCD 1); `'Pendiente'` si es inferido |
| `activo` | boolean | Si atiende; nulo si es inferido |
| `es_inferido` | boolean | `true` si una cita lo menciona y todavía no llegó |
| `lote_id` | string | Lote que fijó los atributos; nulo en la `-1` y en los inferidos |

**`dim_servicio`**: las mismas columnas que `dim_profesional` (`servicio_key`, `servicio_id`, `clinica_id`, `nombre`,
`especialidad`, `activo`, `es_inferido`, `lote_id`), más `duracion_minutos` (int, nulo si es inferido).

**`dim_fecha`**: una fila por día, de 2024-01-01 a 2028-12-31 (1827 días), más la fila `-1`.

| Columna | Tipo | Descripción |
|---|---|---|
| `fecha_key` | int | `aaaammdd`; `-1` = no aplica |
| `fecha` | date | El día |
| `anio`, `trimestre`, `mes` | int | |
| `nombre_mes`, `nombre_dia` | string | En español, de una lista fija: no dependen del idioma de la máquina |
| `anio_mes` | string | `yyyy-MM`, igual que `fact_cita.anio_mes_atencion` |
| `semana_iso` | int | Semana ISO 8601 |
| `dia_semana` | int | 1 lunes … 7 domingo |
| `es_fin_de_semana` | boolean | Sábado o domingo |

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

**`fact_cita`**: una fila por `(clinica_id, cita_id)`, con el estado más reciente de la cita. Una versión nueva reemplaza
la fila; nunca agrega otra.

| Columna | Tipo | Descripción | Origen |
|---|---|---|---|
| `cita_id` | string | Identificador de la cita; con `clinica_id`, la clave de negocio | `cita.id` |
| `clinica_id` | string | Su clínica. Columna del RLS de Superset | `cita.clinica_id` |
| `clinica_key`, `profesional_key`, `servicio_key` | int | Claves sustitutas (o la de un miembro inferido) | Búsqueda por la clave de negocio |
| `fecha_creacion_key` | int | `dim_fecha`, rol creación (día local) | `creada_en` en la zona de la clínica |
| `fecha_atencion_key` | int | `dim_fecha`, rol atención programada | `inicio` en la zona de la clínica |
| `fecha_cierre_key` | int | `dim_fecha`, rol cierre; `-1` si no ha cerrado o no se conoce | `cerrada_en` en la zona de la clínica |
| `estado` | string | RESERVADA, ATENDIDA, AUSENTE, CANCELADA o REPROGRAMADA (degenerada) | `cita.estado` |
| `cita_origen_id` | string | La cita que esta reprograma | `cita.cita_origen_id` |
| `cita_sucesora_id` | string | La cita que reprograma a esta | Calculada por el ETL (ver abajo) |
| `es_reservada` … `es_reprogramada` | int | Exactamente una vale 1: la del estado actual | `estado` |
| `es_por_reprogramacion` | int | 1 si nació de reprogramar otra | `cita_origen_id` no nulo |
| `anticipacion_horas` | double | Horas entre la creación y la atención programada (indicador d) | `inicio − creada_en` |
| `duracion_minutos` | int | Duración programada | `fin − inicio` |
| `creada_en`, `inicio_programado` | timestamp | Reserva y atención, en UTC | `cita.creada_en`, `cita.inicio` |
| `cerrada_en` | timestamp | Cancelación o desenlace, en UTC; nulo si sigue RESERVADA o no se conoce | `cancelada_en`, o `actualizada_en` si `version > 1` ([07](07-transformacion.md), sección 5) |
| `version_aplicada` | int | Versión del OLTP que dejó la fila: impide retrocesos | `cita.version` |
| `lote_id` | string | Último lote que modificó la fila | |
| `cargado_en` | timestamp | Cuándo la escribió el ETL (UTC) | |
| `anio_mes_atencion` | string | **Partición**: mes de atención en hora local de la clínica, `yyyy-MM`. En una tabla Parquet de Spark va al final del esquema | `fecha_atencion` |
- **Partición:** mes de atención programada en la hora local de la clínica. `inicio` es inmutable (trigger 007), pero
  la zona de la clínica se puede editar: una versión nueva de una cita se calcula con la zona vigente y puede caer en
  otro mes. Por eso, al aplicar un lote, el ETL reconstruye la partición nueva **y** la anterior de cada cita que
  cambia, como exige E2-8. Una partición que queda sin citas se retira
  ([07-transformacion.md](07-transformacion.md), sección 9).
- **`cita_sucesora_id`** se calcula de `cita_origen_id`. Si una sucesora llega después que su original, la partición
  de la original también se reconstruye, aunque la original no venga en el lote.

## 4. Tablas de control

| Tabla | Una fila por | Columnas | Para qué |
|---|---|---|---|
| `etl_cuarentena` | Registro rechazado | `lote_id`, `entidad` (cita, clinica, profesional o servicio), `clave` (si se pudo leer), `motivo`, `registro` (la línea original, sin modificar), `detectado_en` | Explicar cada diferencia entre lo leído y lo aplicado (E2-5) |
| `etl_lote` | Lote | `lote_id`, `tipo` (INICIAL o INCREMENTAL), `ventana_desde`, `corte`, `registros_leidos`, `registros_validos`, `registros_rechazados`, `registros_aplicados`, `estado_aplicacion` (PENDIENTE, APLICADO o FALLIDO), `dag_run_id`, `iniciado_en`, `terminado_en` | Qué falta aplicar (`--pendientes`) y las métricas de cada ejecución (E2-6) |
| `etl_publicacion` | Lote y partición | `lote_id`, `particion` (`anio_mes_atencion=yyyy-MM`), `estado` (PREPARADA, PUBLICADA o REVERTIDA), `actualizado_en` | El registro de particiones pendientes y completadas (E2-8) |
| `etl_ultima_carga` | Una sola fila | `ultimo_lote_id`, `completada_en`, `estado_capa` (DISPONIBLE o PUBLICANDO) | El candado de las consultas y la "última carga completada" del dashboard |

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
