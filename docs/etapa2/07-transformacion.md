# Transformación con PySpark: esquema, validación y normalización (E2-5)

Primera parte del ETL de Spark ([analitica/etl/etl/](../../analitica/etl/etl/)): lee los lotes crudos del
[contrato 1](01-contrato-lote-crudo.md), separa los registros válidos de los que van a cuarentena y normaliza fechas y
zonas horarias. Lo que produce lo consumen la deduplicación por versión, las dimensiones y el hecho
([contrato 2](03-contrato-warehouse.md)).

| Módulo | Qué hace |
|---|---|
| [esquemas.py](../../analitica/etl/etl/esquemas.py) | Esquemas explícitos de lectura y de salida, formato de las marcas de tiempo, rango de `dim_fecha`, motivos de cuarentena y su orden |
| [sesion.py](../../analitica/etl/etl/sesion.py) | Sesión de Spark en modo local y en UTC |
| [lotes.py](../../analitica/etl/etl/lotes.py) | Regla del consumidor (solo lotes listos y verificados) y lectura de las líneas |
| [calidad.py](../../analitica/etl/etl/calidad.py) | Validación, cuarentena con motivo y normalización |

## 1. Lectura: solo lotes listos

Antes de que Spark lea nada, `verificar_lote` aplica la regla del consumidor del contrato 1: la carpeta está en
`crudo/lotes/` (la ruta la arma el ETL, así que `_tmp/` nunca se lee), el manifiesto dice `LISTO`, su `lote_id`
coincide con la carpeta, la `esquema_version` es conocida (hoy, 1), están exactamente los cuatro archivos y sus conteos
y SHA-256 en el disco coinciden con el manifiesto.

Si un lote falla, se lanza `LoteNoListo` y **no se lee ningún lote** de la ejecución: la tarea del DAG queda en rojo. Un
lote dañado no se salta, porque saltarlo sería perder sus cambios sin rastro.

Spark lee cada archivo como texto (`spark.read.text`), una fila por línea, para todos los lotes juntos. El `lote_id`
sale de la ruta del archivo. La línea se conserva sin modificar: es lo que se guarda en `etl_cuarentena.registro`.

## 2. Esquema explícito, en dos niveles

1. **Lectura** (`esquemas.CRUDO`): los tipos JSON del contrato 1, con `from_json`. Nada se infiere.
2. **Salida** (`esquemas.CITA_NORMALIZADA` y `DIMENSION_NORMALIZADA`): tipos de Spark ya convertidos. Una prueba
   compara el esquema producido con este, campo por campo.

Las marcas de tiempo se leen como texto y se convierten con un formato fijo, `yyyy-MM-dd'T'HH:mm:ss.SSSSSSX` (UTC, con
microsegundos y `Z`). Así, una fecha mal escrita es un motivo de cuarentena (`formato_invalido`) en vez de un nulo
silencioso o una interpretación tolerante: `2026-11-05T15:00:00Z`, sin microsegundos, se rechaza.

**Detectar un tipo equivocado.** `from_json` deja en nulo un campo que no tiene el tipo del contrato, igual que uno que
viene en `null`. Para distinguirlos, la misma línea se lee también con `json_tuple`, que devuelve el texto de cada clave
tal como venía: si la clave traía un valor pero el campo tipado quedó nulo, es `formato_invalido` (por ejemplo,
`"version": "2"` o `"version": 2.5`); si no traía nada, lo decide la regla de obligatorios.

## 3. Normalización de texto

| Campo | Normalización |
|---|---|
| Todo texto | Sin espacios al inicio ni al final; vacío o solo espacios cuenta como nulo |
| Identificadores (UUID) | En minúscula, y después se valida que sean UUID |
| `estado` | En mayúscula, y después se valida contra los cinco estados del OLTP |
| `zona_horaria` | Sin cambios de mayúsculas: los nombres IANA distinguen mayúsculas |

Normalizar antes de validar evita rechazar un registro correcto por un detalle de forma (`" atendida "`, un UUID en
mayúscula).

## 4. Validación y motivos

Un registro puede tener varios problemas; se registra el **primero** de esta lista que aplique, que va de lo más básico a
lo más específico. Las reglas de citas repiten las restricciones del OLTP (migraciones 004 y 012): el ETL no presume que
el lote las cumpla.

| # | Motivo | Entidad | Regla |
|---|---|---|---|
| 1 | `json_invalido` | todas | La línea no es un objeto JSON |
| 2 | `formato_invalido` | todas | Un campo trae un valor con otro tipo o formato (sección 2) |
| 3 | `campo_obligatorio_nulo` | todas | Falta un campo obligatorio del contrato 1, o es nulo o vacío |
| 4 | `uuid_invalido` | todas | Un identificador no es un UUID |
| 5 | `estado_desconocido` | cita | Estado fuera de `RESERVADA`, `ATENDIDA`, `AUSENTE`, `CANCELADA`, `REPROGRAMADA` |
| 6 | `version_invalida` | cita | `version < 1` |
| 7 | `fin_antes_de_inicio` | cita | `fin <= inicio` |
| 8 | `cancelacion_inconsistente` | cita | `CANCELADA` sin `cancelada_en`, u otro estado con `cancelada_en` |
| 9 | `cita_origen_invalida` | cita | La cita se reprograma a sí misma |
| 10 | `zona_horaria_invalida` | clínica | La zona no está entre las que conoce la JVM de Spark |
| 11 | `duracion_invalida` | servicio | `duracion_minutos <= 0` |
| 12 | `zona_horaria_desconocida` | cita | Su clínica no llegó válida en los lotes leídos |
| 13 | `fecha_fuera_de_rango` | cita | Una fecha local (atención, creación o cierre) cae fuera de `dim_fecha` (2024-01-01 a 2028-12-31) |

Cada línea leída termina en las válidas o en la cuarentena, nunca en ambas ni en ninguna: **leídos = válidos +
rechazados**, y una prueba lo comprueba para las cuatro entidades.

Las zonas se validan contra la lista de la JVM (`java.time.ZoneId`) y no contra la de Python, porque es la JVM la que
hace la conversión: así `from_utc_timestamp` nunca recibe una zona que no sabe interpretar.

**Qué no se valida aquí:** los duplicados y las versiones atrasadas son registros válidos y pasan tal cual; los
resuelve la deduplicación por versión. Una cita cuyo profesional o servicio no llegó tampoco se rechaza: se resuelve con
un miembro inferido al armar el hecho (contrato 2).

## 5. Fechas y zonas horarias

Los `TIMESTAMP` se guardan como instantes UTC (la sesión de Spark corre con `spark.sql.session.timeZone = UTC`). Lo que
depende del calendario local se calcula con la zona de **la clínica de cada cita**:

| Columna | Cálculo |
|---|---|
| `cerrada_en` | `cancelada_en` si está CANCELADA; `actualizada_en` si está ATENDIDA, AUSENTE o REPROGRAMADA; nula si sigue RESERVADA |
| `fecha_atencion`, `fecha_creacion`, `fecha_cierre` | Fecha local de `inicio`, `creada_en` y `cerrada_en` |
| `fecha_*_key` | Las mismas, como `aaaammdd`; `fecha_cierre_key = -1` si sigue RESERVADA |
| `anio_mes_atencion` | `yyyy-MM` local de la atención: la partición de `fact_cita` |
| `anticipacion_horas` | `inicio - creada_en` en horas. Es una resta de instantes: no depende de la zona |
| `duracion_minutos` | `fin - inicio` en minutos enteros |

`actualizada_en` es la fecha del desenlace porque, tras el trigger de la migración 012, una cita que deja de estar
RESERVADA ya no admite cambios: su última modificación es la que la cerró.

Ejemplos del conjunto de control: A06 empieza el 1 de diciembre a las 05:30 UTC, que en Costa Rica es el 30 de noviembre
a las 23:30, así que su partición es `2026-11`. Ese mismo instante en una clínica de Bogotá (UTC-5) es el 1 de diciembre
a las 00:30: partición `2026-12`.

**Zona vigente.** Cada lote trae la instantánea completa de clínicas. Si en los lotes leídos una clínica aparece con
zonas distintas, todas sus citas usan la del lote más reciente.

**Clínica desconocida: cuarentena, no miembro inferido.** El contrato 2 dice que una referencia faltante crea un miembro
inferido. Para profesionales y servicios se mantiene, pero una clínica sin zona horaria no permite calcular ni la fecha
local ni la partición, y usar una zona por defecto ubicaría mal las citas de otras zonas sin avisar. Por eso esas citas
van a cuarentena con `zona_horaria_desconocida`. En la práctica no debería ocurrir: el extractor lee las clínicas
después de las citas, en la misma pausa, y el OLTP tiene la llave foránea. **Pendiente de acordar con Persona A** para
reflejarlo en el contrato 2.

## 6. Límites conocidos

- Una anticipación negativa (cita registrada después de su hora) no se rechaza: el OLTP la permite. Se refleja tal cual
  en el indicador d).
- El rango de `dim_fecha` es fijo. Una prueba de recorrido real (CA2) debe crear sus citas dentro de él: las pruebas
  del extractor usan fechas de 2031, que aquí irían a cuarentena.
- Si la sesión de Spark no estuviera en UTC, las fechas locales saldrían corridas. `sesion.crear_sesion` la fija
  siempre, incluso sobre una sesión que ya existía.

## 7. Pruebas

```bash
docker compose --profile pruebas run --rm pruebas-etl
```

También corren desde `pruebas.ps1` y `pruebas.sh`. Usan el mismo generador del conjunto de control y comparan contra
los valores calculados a mano en [04-conjunto-control.md](04-conjunto-control.md).

| Prueba | Qué verifica | CA / E2 |
|---|---|---|
| `test_lotes.py` | Un lote en `_tmp/`, sin manifiesto, con manifiesto inválido, truncado, alterado o incompleto no se lee; un lote malo impide leer los demás | CA4, E2-3 |
| `test_conteos_por_lote`, `test_ninguna_linea_se_pierde` | Leídos, válidos y rechazados de la sección 4.5; nada se pierde | CA5, E2-5 |
| `test_cuarentena_del_lote_2` | Q01, Q02 y Q03 con su motivo y la línea original | CA5, E2-5 |
| `test_motivo_de_cuarentena` | Un caso por motivo, más la prioridad entre dos problemas | CA5, E2-5 |
| `test_mes_local_y_anticipacion` | Partición y anticipación de las 18 citas de la sección 2 | CA6, E2-5 |
| `test_zona_horaria_*`, `test_el_mismo_instante_*` | Cambio de día y de mes por zona horaria; cada clínica con la suya | E2-5, E2-7 |
| `test_fecha_de_cierre`, `test_duracion_en_minutos` | Cierre por estado y duración | E2-5 |
| `test_normalizacion_de_texto` | Mayúsculas, espacios y texto vacío se normalizan | E2-5 |
| `test_dimensiones_invalidas` | Clínica con zona inválida (y sus citas), profesional y servicio inválidos | CA5, E2-5 |
| `test_esquemas_de_salida` | El esquema producido es exactamente el declarado | E2-5 |
