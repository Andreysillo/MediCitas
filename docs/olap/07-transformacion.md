# Transformación con PySpark: validación, cuarentena, deduplicación, dimensiones y hecho (E2-5, E2-7, E2-8)

La fase `transformar` del ETL de Spark ([analitica/etl/etl/](../../analitica/etl/etl/)): lee los lotes crudos del
[contrato 1](01-contrato-lote-crudo.md), separa los registros válidos de los que van a cuarentena, normaliza fechas y
zonas horarias, deduplica por versión contra lo ya publicado y deja en el staging las dimensiones y las particiones
afectadas del hecho ([contrato 2](03-contrato-warehouse.md)), listas para validar y publicar.

| Módulo | Qué hace |
|---|---|
| [esquemas.py](../../analitica/etl/etl/esquemas.py) | Esquemas explícitos de lectura y de salida, formato de las marcas de tiempo, rango de `dim_fecha`, motivos de cuarentena y su orden |
| [sesion.py](../../analitica/etl/etl/sesion.py) | Sesión de Spark en modo local y en UTC |
| [lotes.py](../../analitica/etl/etl/lotes.py) | Regla del consumidor (solo lotes listos y verificados) y lectura de las líneas |
| [calidad.py](../../analitica/etl/etl/calidad.py) | Validación, cuarentena con motivo y normalización |
| [versiones.py](../../analitica/etl/etl/versiones.py) | Deduplicación por versión dentro de la ejecución y contra el warehouse; instantánea vigente de las dimensiones |
| [cuarentena.py](../../analitica/etl/etl/cuarentena.py) | `etl_cuarentena` nueva en el staging, reemplazando las filas de los lotes reprocesados |
| [dimensiones.py](../../analitica/etl/etl/dimensiones.py) | Dimensiones completas con claves sustitutas estables (SCD 1), miembros inferidos, fila -1 y `dim_fecha` |
| [hecho.py](../../analitica/etl/etl/hecho.py) | `fact_cita`: solo las particiones afectadas, completas, incluidas las de citas que cambian de partición; `cita_sucesora_id` |
| [transformar.py](../../analitica/etl/etl/transformar.py) | La fase `transformar`: lee, valida, deduplica, prepara el staging y deja las métricas por lote |
| [rutas.py](../../analitica/etl/etl/rutas.py) | Rutas del warehouse, del staging y del diario de publicación |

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
| `cerrada_en` | `cancelada_en` si está CANCELADA; `actualizada_en` si está ATENDIDA, AUSENTE o REPROGRAMADA con `version > 1`; nula si sigue RESERVADA o si su cierre es desconocido (ver abajo) |
| `fecha_atencion`, `fecha_creacion`, `fecha_cierre` | Fecha local de `inicio`, `creada_en` y `cerrada_en` |
| `fecha_*_key` | Las mismas, como `aaaammdd`; `fecha_cierre_key = -1` si sigue RESERVADA |
| `anio_mes_atencion` | `yyyy-MM` local de la atención: la partición de `fact_cita` |
| `anticipacion_horas` | `inicio - creada_en` en horas. Es una resta de instantes: no depende de la zona |
| `duracion_minutos` | `fin - inicio` en minutos enteros |

`actualizada_en` es la fecha del desenlace porque, tras el trigger de la migración 012, una cita que deja de estar
RESERVADA ya no admite cambios: su última modificación es la que la cerró.

**Cierre desconocido.** Una cita ATENDIDA, AUSENTE o REPROGRAMADA con `version = 1` nunca pasó por ese trigger: es
anterior a la 012, o de la semilla, que lo apaga para fabricar su historia ([02](02-estrategia-corte.md), sección 1).
Su `actualizada_en` no es la fecha del desenlace (en las existentes quedó la de creación), así que `cerrada_en` es nula
y `fecha_cierre_key = -1`, en vez de inventar una fecha de cierre anterior a la propia cita. Una CANCELADA sí conoce su
cierre aunque tenga `version = 1`, porque el OLTP exige `cancelada_en`. Ningún indicador usa la fecha de cierre.

Ejemplos del conjunto de control: A06 empieza el 1 de diciembre a las 05:30 UTC, que en Costa Rica es el 30 de noviembre
a las 23:30, así que su partición es `2026-11`. Ese mismo instante en una clínica de Bogotá (UTC-5) es el 1 de diciembre
a las 00:30: partición `2026-12`.

**Zona vigente.** Cada lote trae la instantánea completa de clínicas. Si en los lotes leídos una clínica aparece con
zonas distintas, todas sus citas usan la del lote más reciente.

**Clínica desconocida: cuarentena, no miembro inferido.** El contrato 2 dice que una referencia faltante crea un miembro
inferido. Para profesionales y servicios se mantiene, pero una clínica sin zona horaria no permite calcular ni la fecha
local ni la partición, y usar una zona por defecto ubicaría mal las citas de otras zonas sin avisar. Por eso esas citas
van a cuarentena con `zona_horaria_desconocida`. En la práctica no debería ocurrir: el extractor lee las clínicas
después de las citas, en la misma pausa, y el OLTP tiene la llave foránea. Acordado entre los dos integrantes y
reflejado en el contrato 2.

## 6. Deduplicación por versión entre ejecuciones

Una cita se identifica por `(clinica_id, cita_id)` y su `version` sube en cada cambio confirmado (migración 012). La
deduplicación tiene dos pasos, en la misma consulta de Spark:

1. **Dentro de la ejecución:** de todas las copias de una cita (duplicados de un lote, relecturas del corte, varios
   lotes a la vez), gana la de mayor versión; si empatan, la del lote más reciente. Las copias empatadas son el mismo
   estado confirmado, así que el desempate solo hace el resultado determinista. Para copias que el OLTP nunca
   produciría (misma versión y mismo lote, contenido distinto) se sigue ordenando por `actualizada_en` y luego por
   **todas las demás columnas**: solo empatan dos filas idénticas, y la ganadora no depende del orden en que Spark leyó
   los archivos (prueba `test_misma_version_con_contenido_distinto_*`).
2. **Contra el warehouse:** la ganadora solo cambia el hecho si su versión es **mayor** que la `version_aplicada` que
   `fact_cita` ya tiene publicada. Esto es lo que hace que la deduplicación funcione entre ejecuciones y no solo dentro
   de un DataFrame.

Cada cita válida queda clasificada, así que toda diferencia entre lo leído y lo aplicado tiene explicación:

| Clasificación | Cuándo | Ejemplo del control |
|---|---|---|
| `APLICADA` | Es la ganadora y su versión es nueva: cambia el hecho | A05 v2 en el lote 2 |
| `REPETIDA` | Misma versión que la que queda vigente | B05 duplicada; C01 y C02 releídas; el lote 2 aplicado por segunda vez |
| `ATRASADA` | Versión menor que la aplicada o que otra copia de la ejecución | A05 v1 en el lote 3 |

Las `APLICADA` son los **cambios** que recibe la reconstrucción de particiones, con una columna más:
`anio_mes_anterior`, la partición donde la cita ya vivía (nula si es nueva). Así se reconstruyen tanto la partición
nueva como la anterior, como pide E2-8 (sección 9).

**Varios lotes juntos dan lo mismo que aplicarlos en orden** (06-dag.md, sección 2). Una prueba lo comprueba: los tres
lotes de control en una sola ejecución dejan el mismo hecho que aplicarlos uno por uno. En ese caso, el "aplicado" se lo
lleva el lote de la copia ganadora.

**Dimensiones.** No tienen versión: cada lote trae su instantánea completa. `vigentes()` deja una fila por clave de
negocio, la del lote más reciente. La misma función da la zona horaria vigente de cada clínica (sección 5).

## 7. Cuarentena

`etl_cuarentena` es pequeña (solo rechazos), así que se reconstruye completa, como las dimensiones:

```
nueva = (cuarentena publicada SIN las filas de los lotes de esta ejecución)  ∪  (rechazos de esta ejecución)
```

Reemplazar las filas de un lote, en vez de agregarlas, la hace idempotente: reprocesar el lote 2 deja otra vez sus tres
rechazos, no seis. Y si cambia una regla de validación, reprocesar el lote deja los motivos nuevos. Al reprocesar,
`detectado_en` toma la hora de la nueva detección.

La tabla nueva se escribe en `_staging/<lote>/etl_cuarentena/` y se hace visible **en la publicación**, junto con el
hecho y las dimensiones: nunca se ve la cuarentena de un lote cuyo hecho todavía no se publicó. Para la publicación es
una entrada más del diario, como una dimensión (`"tabla": "etl_cuarentena", "particion": null`).

## 8. Dimensiones: claves estables, SCD tipo 1 y dimensiones faltantes

Clínica, profesional y servicio son pequeñas, así que se reconstruyen **completas** en cada ejecución, en
`_staging/<lote>/dim_*` ([dimensiones.py](../../analitica/etl/etl/dimensiones.py)). Lo que no puede cambiar al
reconstruirlas es la clave sustituta de cada clave de negocio, porque los hechos ya publicados apuntan a ella:

```
nueva = publicada  ⟗(clave de negocio)  candidatos
candidatos = instantánea vigente de los lotes (la del lote más reciente)  ∪  miembros inferidos
```

| Caso | Resultado |
|---|---|
| La clave ya estaba publicada | Conserva su clave sustituta. Los atributos se sobrescriben (SCD 1) si la instantánea es igual o más reciente que la que los fijó |
| La clave es nueva | Clave = la mayor existente + `row_number()` en orden de clave de negocio (determinista) |
| La instantánea ya no trae una clave publicada | Se conserva tal cual: un hecho publicado puede apuntarle |
| Fila -1 | Siempre presente: `Desconocido`, sin clave de negocio ni clínica, así ninguna regla de seguridad por clínica la toma como propia |

**Por qué cada dimensión guarda `lote_id`.** Reprocesar un periodo viejo (`desde`/`hasta`, 06-dag.md) vuelve a leer
instantáneas viejas. Sin saber qué instantánea fijó los atributos publicados, SCD 1 los sobrescribiría con los antiguos.
Por eso un candidato solo reemplaza los atributos si su `lote_id` es mayor o igual que el de la fila publicada; los
nombres de lote ordenan por corte, así que se comparan como texto. La columna está en el contrato 2 (sección 2).

**Política de dimensiones faltantes.**

- **Profesional o servicio:** si una cita que va a cambiar el hecho (`APLICADA`) referencia una clave que no está ni
  publicada ni en la instantánea, se crea un **miembro inferido**: la clave de negocio, la clínica de la cita,
  `'Pendiente'` en los textos, nulo en lo demás (`activo`, `duracion_minutos`), `es_inferido = true` y `lote_id` nulo.
  Cuando una instantánea lo trae, se completa con la **misma** clave sustituta y `es_inferido = false`. Así el hecho
  nunca pierde la cita ni apunta a una clave inexistente. Ejemplo del control: P6 tras el lote 2 y tras el lote 3.
- **Solo infieren las citas `APLICADA`:** una versión atrasada o repetida no cambia el hecho, así que no deja un
  "Pendiente" huérfano.
- **Clínica:** no se infiere. Sus citas ya fueron a cuarentena con `zona_horaria_desconocida` (sección 5), así que
  `dim_clinica.es_inferido` siempre es `false`.

**`dim_fecha`** no depende de los lotes: se genera para el rango fijo (2024-01-01 a 2028-12-31, 1827 días) más la fila
`-1` ("No aplica", la fecha de cierre de una cita que no cerró), y solo se prepara si todavía no está publicada. Los
nombres de mes y día salen de una lista fija en español, no del idioma de la JVM; `dia_semana` va de 1 (lunes) a 7
(domingo) y `semana_iso` sigue ISO 8601.

**Qué se pierde con SCD 1.** Un hecho siempre muestra los atributos **actuales** de su profesional o servicio. Si un
profesional cambia de especialidad, sus citas anteriores aparecen con la especialidad nueva y ya no se puede saber
cuántas atendió con la anterior. Tampoco queda registro de cuándo cambió un nombre o se desactivó un servicio. Es
aceptable para los cuatro indicadores, que se desglosan por profesional o servicio (su identidad), no por sus atributos
en el tiempo. Conservar esa historia es SCD 2, el módulo de los grupos de tres.

## 9. El hecho: solo las particiones afectadas

Parquet no actualiza filas: para cambiar una cita hay que reescribir su partición entera. `fact_cita` está particionada
por `anio_mes_atencion` (contrato 2, sección 3), y cada ejecución reescribe **solo las particiones que algo cambia**,
cada una **completa**, en `_staging/<lote>/fact_cita/anio_mes_atencion=yyyy-MM/`
([hecho.py](../../analitica/etl/etl/hecho.py)):

```
afectadas = { anio_mes_atencion de cada cambio }                donde la cita va a vivir
          ∪ { anio_mes_anterior de cada cambio }                donde vivía (E2-8)
          ∪ { partición de cada cita publicada cuya sucesora cambia }

nueva(p)  = filas publicadas de p  SIN las citas que cambian    se copian tal cual, hasta cargado_en
          ∪ cambios cuyo mes es p
```

- **Solo los cambios (`APLICADA`) afectan particiones.** Una copia repetida o atrasada no cambia ninguna fila, así que
  no hace reescribir nada: repetir el lote 2 deja la lista de particiones vacía y no se escribe ningún archivo del
  hecho (CA3). La regla "gana la versión mayor; si empatan, se queda la que estaba" ya se aplicó al clasificar
  (sección 6).
- **Citas que cambian de partición.** Quitar las citas que cambian de **todas** las particiones afectadas es lo que
  mueve una cita: sale de la anterior y entra en la nueva, sin quedar dos veces ni ninguna. `inicio` es inmutable en el
  OLTP (trigger 007), pero el mes local también depende de la zona de la clínica, y esa sí se puede editar: si una
  clínica cambia de zona, cada cita suya que llegue con una versión nueva se calcula con la zona nueva y puede pasar
  de mes. Las que no vuelven a llegar se quedan donde estaban, con sus fechas locales de entonces.
- **Partición que queda vacía.** Si todas sus citas se mudaron, no se escribe nada para ella y el resumen la reporta
  con `filas = 0`: la publicación la retira (respaldo y `DROP PARTITION`) en vez de dejar visible la copia vieja.
- **`cita_sucesora_id`.** La calcula el ETL: la cita cuyo `cita_origen_id` apunta a esta, en la misma clínica (en el
  OLTP es única e inmutable, migraciones 004 y 007). Se busca en el hecho tal como va a quedar, así que funciona en
  los dos órdenes: si la sucesora llega después que la original, la partición de la original también se reescribe
  aunque la original no venga en el lote; si la original llega después, encuentra a su sucesora ya publicada. Una
  sucesora registrada nunca se borra.
- **Claves sustitutas** de las dimensiones **del staging**, que se publican junto con el hecho y ya incluyen los
  miembros inferidos. Se buscan con un join izquierdo: si faltara una, la fila queda con la clave nula en vez de
  desaparecer, y la validación del staging (contrato 2, sección 5) detiene la publicación.
- **Columnas calculadas:** una bandera por estado (exactamente una vale 1), `es_por_reprogramacion`,
  `inicio_programado = inicio`, `version_aplicada = version`, `cargado_en` (la hora de la ejecución) y `lote_id` (el
  de la copia ganadora).

Spark lee del hecho publicado solo las carpetas de los meses afectados (filtro por la columna de partición). Para
calcular cuáles son lee de todo el hecho unas pocas columnas (claves, partición y reprogramación), lo mismo que ya
hace la deduplicación. Cada partición se escribe en un solo archivo.

El resumen de la fase trae la lista, que es la que usará el diario de publicación
([05](05-publicacion-recuperacion.md)):

```json
"particiones": [
  {"particion": "anio_mes_atencion=2026-11", "filas": 9, "nueva": false},
  {"particion": "anio_mes_atencion=2026-12", "filas": 9, "nueva": false}
]
```

`nueva` indica que la partición no existe todavía en lo visible: revertirla es borrarla.

Ejemplos del control: el lote 1 crea `2026-11` (9 filas) y `2026-12` (4); el lote 2 reescribe las dos (9 y 9; A06 es
la única de noviembre que cambia, y las otras 8 se copian); el lote 3 solo reescribe `2026-12`, y los archivos de
noviembre no se tocan.

## 10. La fase `transformar`

`transformar(spark, data_root, lotes)` ([transformar.py](../../analitica/etl/etl/transformar.py)) solo escribe en
`_staging/<lote más reciente>/`: nada visible cambia. Siguen `validar` y `publicar` ([05](05-publicacion-recuperacion.md)).

```mermaid
flowchart TD
    A[lotes pedidos] --> B{¿lista vacía?}
    B -- sí --> Z[termina bien, sin tocar nada]
    B -- no --> C{¿hay diario de una publicación en curso?}
    C -- sí --> X[falla: primero recuperar]
    C -- no --> D[borra todo _staging/: se puede repetir desde cero]
    D --> E[lee y verifica los lotes · sección 1]
    E --> F[valida y normaliza, una sola vez · secciones 2 a 5]
    F --> G[rechazadas → etl_cuarentena · sección 7]
    F --> H[válidas → deduplica por versión · sección 6]
    H --> I[dimensiones completas y dim_fecha · sección 8]
    I --> J[particiones afectadas de fact_cita · sección 9]
    G & J --> K[metricas.json: falla si leídos ≠ válidos + rechazados]
```

- **`metricas.json`** trae, por lote y en total, `leidos`, `validos`, `rechazados`, `rechazados_dimensiones`,
  `aplicados`, `repetidos` y `atrasados`; por dimensión, `filas` e `inferidas`; y la lista de `particiones`. Es la línea
  JSON que imprime el comando, y de ahí salen los conteos de `etl_lote` y las entradas del diario.
- **El archivo de citas se interpreta una sola vez:** las válidas y las rechazadas salen del mismo resultado en caché
  (`transformar.MATERIALIZAR_CITAS`), que guarda la línea original solo en las rechazadas. Es la optimización medida de
  E2-12 ([13](13-optimizacion.md)).

## 11. Límites conocidos

- Una anticipación negativa (cita registrada después de su hora) no se rechaza: el OLTP la permite. Se refleja tal cual
  en el indicador d).
- El rango de `dim_fecha` es fijo (2024 a 2028). Una cita fuera de él va a cuarentena con `fecha_fuera_de_rango`: por
  eso la prueba CA2 reserva en fechas actuales, y las del extractor, que usan fechas de 2031, no pasan por el ETL.
- Si la sesión de Spark no estuviera en UTC, las fechas locales saldrían corridas. `sesion.crear_sesion` la fija
  siempre, incluso sobre una sesión que ya existía.
- Si una clínica cambia de zona horaria, solo se recalculan las citas suyas que vuelven a llegar (sección 9). Las demás
  conservan las fechas locales y la partición con que se cargaron: recalcularlas todas exigiría reescribir cada
  partición de esa clínica por un cambio que no vino en ningún lote de citas.

## 12. Pruebas

```bash
docker compose --profile pruebas run --rm pruebas-etl
```

También corren desde `scripts/pruebas.ps1` y `scripts/pruebas.sh`. Usan el mismo generador del conjunto de control y comparan contra
los valores calculados a mano en [04-conjunto-control.md](04-conjunto-control.md).

| Archivo | Qué demuestra (secciones de este documento) | CA / E2 |
|---|---|---|
| [test_lotes.py](../../analitica/etl/tests/test_lotes.py) | Un lote en `_tmp/`, sin manifiesto, truncado, alterado o incompleto no se lee, y detiene la ejecución (1) | CA4, E2-3 |
| [test_calidad.py](../../analitica/etl/tests/test_calidad.py) | Un caso por cada motivo de cuarentena y su prioridad; nada se pierde (`leídos = válidos + rechazados`); fechas locales, partición, anticipación y cierre de las 18 citas del control; normalización (2 a 5) | CA5, CA6, E2-5 |
| [test_versiones.py](../../analitica/etl/tests/test_versiones.py) | Lote 2 tras el 1: 9 aplicadas y 3 repetidas; la versión atrasada no revierte; repetir un lote no cambia nada; varios lotes juntos = en orden; desempate determinista; reintento desde cero (6, 7, 10) | CA3, CA5, E2-5, E2-6 |
| [test_dimensiones.py](../../analitica/etl/tests/test_dimensiones.py) | Claves estables; P6 "Pendiente" tras el lote 2 y completo tras el 3 con la misma clave; un lote viejo no revierte atributos; `dim_fecha` (8) | CA3, E2-7 |
| [test_hecho.py](../../analitica/etl/tests/test_hecho.py) | Particiones afectadas de cada lote y citas por estado de las tablas 4.1 a 4.3; el lote 3 no toca noviembre; una cita que cambia de partición; `cita_sucesora_id` en los dos órdenes (9) | CA3, CA6, E2-8 |

El detalle de cada prueba está en su docstring, y el de la publicación, el catálogo y los indicadores en
[05](05-publicacion-recuperacion.md), [03](03-contrato-warehouse.md) y [11](11-indicadores.md). Entre ejecuciones, estas
pruebas usan `publicar_simulado` (conftest.py): reemplaza las particiones del staging sin diario ni respaldo, que es lo
que agrega la publicación real.

Las 102 pruebas del ETL tardan unos 15 minutos: cada `transformar` lanza unos 65 trabajos de Spark, y las pruebas
encadenan varios.
