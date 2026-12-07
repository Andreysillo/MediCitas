# Protocolo de publicación y recuperación de particiones (E2-8, CA4)

Este documento define cómo el ETL hace visibles los cambios de un lote en el warehouse sin exponer resultados parciales,
y cómo se vuelve a un estado completo si algo falla a mitad. Las rutas y tablas están en el
[contrato 2](03-contrato-warehouse.md).

| Módulo de [analitica/etl/etl/](../../analitica/etl/etl/) | Qué hace |
|---|---|
| `validacion.py` | Fase `validar`: las reglas del contrato 2 (sección 5) sobre el staging |
| `publicacion.py` | Fases `publicar` y `recuperar`: diario, intercambio, rollback |
| `control.py` | `etl_lote`, `etl_publicacion` y `etl_ultima_carga` (el bloqueo) |
| `catalogo.py` | Tablas y particiones en el Hive Metastore, y `REFRESH TABLE` en el Thrift Server |
| `__main__.py` | Los comandos `python -m etl ...` que llama el DAG ([06](06-dag.md), sección 4) |

## 1. El problema

Parquet no tiene `UPDATE` ni `MERGE` transaccional. Un lote puede tocar varias particiones de `fact_cita` y varias
dimensiones, y sobrescribir directorios no es atómico entre varios de ellos: si el proceso muere después de reemplazar
noviembre y antes de reemplazar diciembre, el warehouse queda con mitad de un lote. Eso no puede verse nunca desde
Superset.

La solución tiene tres piezas:

1. **Preparar todo aparte** (`_staging`) y validarlo antes de tocar lo visible.
2. **Bloquear las consultas** mientras se intercambian los directorios.
3. **Guardar lo reemplazado** (`_respaldo`) y llevar un **diario** en disco, para revertir con exactitud si hay una
   falla.

## 2. Qué se reconstruye

El enunciado exige reconstruir solo las particiones afectadas (E2-8):

```
afectadas = { mes local de cada cita del lote que cambia el hecho }
          ∪ { partición donde ya vivía cada una de esas citas en fact_cita }
          ∪ { partición de cada cita publicada cuya cita_sucesora_id cambia }
```

"Cambia el hecho" es una versión mayor que la `version_aplicada` (las `APLICADA` de
[07-transformacion.md](07-transformacion.md), sección 6): una copia repetida o atrasada no afecta ninguna partición, así
que repetir un lote no reescribe nada. La segunda parte cubre una cita que cambia de partición, que ocurre si su
clínica cambia de zona horaria. La tercera, una reprogramación cuya original ya estaba publicada en otro mes.

Para cada partición afectada:

```
nueva = (filas actuales de la partición, sin las citas que cambian)  ∪  (citas que cambian y caen en ella)
```

- Las citas que no cambian se copian tal cual: ninguna desaparece.
- Una versión menor o igual a `version_aplicada` no reemplaza nada: así una versión atrasada no revierte un estado.
- Una partición puede quedar **vacía** si todas sus citas se mudaron. Su entrada del diario se publica igual: la
  actual pasa al respaldo y no se pone nada en su lugar (y `ALTER TABLE ... DROP IF EXISTS PARTITION`). Revertirla es
  restaurar el respaldo, como cualquier otra, y volver a registrarla con `ADD IF NOT EXISTS PARTITION`.
- Las dimensiones son pequeñas y se reconstruyen completas, conservando sus claves sustitutas (contrato 2, sección 2).

`transformar` deja la lista en `metricas.json` (`particiones`, con `filas` y `nueva` de cada una;
[07-transformacion.md](07-transformacion.md), sección 9). De ella salen las entradas del diario.

## 3. El diario de publicación

La fuente de verdad de una publicación en curso es un archivo JSON, no una tabla:

```
/data/control/publicacion_en_curso.json
```

```json
{
  "lote_id": "L20261220T000000Z",
  "lotes": ["L20261220T000000Z"],
  "fase": "PUBLICANDO",
  "particiones": [
    { "tabla": "fact_cita", "particion": "anio_mes_atencion=2026-11", "vacia": false, "nueva": false },
    { "tabla": "fact_cita", "particion": "anio_mes_atencion=2026-12", "vacia": false, "nueva": false },
    { "tabla": "dim_profesional", "particion": null, "vacia": false, "nueva": false },
    { "tabla": "etl_cuarentena", "particion": null, "vacia": false, "nueva": false }
  ],
  "lotes_aplicados": [ { "lote_id": "L20261220T000000Z", "registros_leidos": 15, "...": "..." } ]
}
```

**`fase` decide qué hace la recuperación.** Pasar de una a otra es un solo `rename`: ese es el punto sin retorno.

```mermaid
stateDiagram-v2
    [*] --> PUBLICANDO: publicar escribe el diario
    PUBLICANDO --> COMPLETADA: carpetas intercambiadas, metastore y REFRESH listos
    PUBLICANDO --> Revertido: falla, y recuperar lo deja como estaba
    COMPLETADA --> Terminado: etl_lote, etl_publicacion, consultas habilitadas
    Revertido --> [*]: diario borrado
    Terminado --> [*]: diario borrado
    note right of COMPLETADA: si algo falla aquí, recuperar termina, no revierte
```

- Se escribe siempre con archivo temporal y renombrado, así que nunca queda a medias.
- `nueva = true` marca una carpeta que no existía antes: revertirla es quitarla, porque no hay respaldo.
- `vacia = true` marca una partición que se retira (sección 2).
- `lotes_aplicados` son las filas de `etl_lote`: con ellas se puede terminar una publicación sin el staging.
- Se usa un archivo porque un `rename` es atómico y escribir una tabla Parquet no: la recuperación tiene que poder
  confiar en lo que lee, incluso justo después de una falla.

## 4. Bloqueo de las consultas

Superset consulta **datasets virtuales**, nunca las tablas base, y cada dataset incluye la condición de capa
disponible:

```sql
SELECT f.*
FROM medicitas_dw.fact_cita f
CROSS JOIN (SELECT 1 AS capa FROM medicitas_dw.etl_ultima_carga
            HAVING count(*) = 1 AND max(estado_capa) = 'DISPONIBLE') disponible
```

- Mientras `estado_capa = 'PUBLICANDO'`, los datasets no devuelven filas.
- Si `etl_ultima_carga` quedara vacía o dañada por una falla al escribirla, tampoco devuelven filas. **Falla hacia el
  lado seguro**: es preferible un dashboard vacío a uno con medio lote.
- **Una consulta que empezó antes del bloqueo** tampoco mezcla cargas. Spark decide qué archivos del hecho va a leer
  antes de leer `etl_ultima_carga`, y esa tabla cambia de archivo en cada escritura: la consulta lee el estado anterior
  (con los archivos anteriores) o falla porque algún archivo ya no está. Se repite y listo.
- El dashboard incluye un gráfico, fuera de ese bloqueo, que muestra `estado_capa` y `completada_en`, para que se vea
  "Capa en actualización" y no un tablero vacío sin explicación.
- Las cuentas de clínica no tienen SQL Lab ni acceso a las tablas base (E2-10), así que no pueden saltarse el bloqueo.

**Caché de Superset.** Durante la publicación, lo que esté en caché es el resultado completo **anterior**, no un
resultado parcial. Al terminar la publicación, el DAG invalida la caché de los datasets (API de Superset) para que la
siguiente consulta lea la carga nueva. Además, los gráficos tienen un `cache_timeout` corto como red de seguridad.
Ambas cosas están en [10-superset.md](10-superset.md), sección 5.

## 5. Publicación paso a paso

| # | Fase | Paso | Si falla aquí |
|---|---|---|---|
| 1 | `transformar` | Calcular las particiones afectadas (sección 2) y escribirlas con las dimensiones y la cuarentena en `_staging/<lote_id>/` | Nada visible cambió; el reintento empieza de cero |
| 2 | `validar` | Comprobar el staging (contrato 2, sección 5) y marcarlo como validado. Particiones en `PREPARADA` | La tarea falla, nada visible cambió y los lotes quedan `FALLIDO` en `etl_lote` |
| 3 | `publicar` | Crear en el metastore las tablas que falten | Nada visible cambió |
| 4 | | Escribir el diario con `fase = "PUBLICANDO"` | Si se escribió, la recuperación revierte (no hay nada movido) |
| 5 | | `estado_capa = 'PUBLICANDO'`: consultas bloqueadas | Se revierte |
| 6 | | Por cada entrada: lo visible a `_respaldo/<lote_id>/…` y el staging a la ruta final | **Estado mixto, bloqueado**: se revierte |
| 7 | | Particiones del metastore iguales a las del disco: `ADD` las que faltan, `DROP` las que sobran | Ídem |
| 8 | | `REFRESH TABLE` de cada tabla tocada, **en el Spark Thrift Server** | Ídem |
| 9 | | Diario con `fase = "COMPLETADA"` | **Punto sin retorno**: desde aquí se termina, no se revierte |
| 10 | | `APLICADO` en `etl_lote` y `PUBLICADA` en `etl_publicacion` | Se termina |
| 11 | | `estado_capa = 'DISPONIBLE'`, `ultimo_lote_id` y `completada_en` | Se termina |
| 12 | | Borrar `_respaldo/` y `_staging/<lote_id>/`, y al final el diario | Se termina |
| 13 | `invalidar_cache` | Invalidar la caché de Superset ([10](10-superset.md), sección 5) | No afecta la corrección |

`publicar` solo acepta un staging validado y preparado para exactamente esos lotes. Reprocesar un lote viejo no hace
retroceder `ultimo_lote_id`.

**Nota sobre `REFRESH TABLE`.** El Thrift Server es un proceso Spark separado de los jobs y guarda en memoria la lista de
archivos de cada tabla. Si no responde, la publicación no termina y las consultas siguen bloqueadas.

Comprobado el 2026-12-04: cada conexión del Thrift Server tiene su propia sesión, y el `REFRESH` solo llega a la que lo
manda. Una conexión **nueva** (por defecto, Superset abre una por consulta) lee siempre lo último. Una que ya estaba abierta **falla**
("archivo no encontrado") hasta que ejecuta su propio `REFRESH`; nunca devuelve datos parciales. Con
`--conf spark.sql.hive.thriftServer.singleSession=true` en `spark-thrift`, el `REFRESH` les llega a todas.

**Otro `DATA_ROOT`** (el experimento de rendimiento) publica igual, pero no registra nada en el metastore: solo lo hace el
warehouse configurado en `spark.sql.warehouse.dir`.

## 6. Recuperación

Es la **primera tarea de cada ejecución del DAG**. `publicar` también la ejecuta al empezar, porque Airflow reintenta esa
tarea sola. Si no existe el diario, no hace nada (ni arranca Spark). Si existe con `fase = "COMPLETADA"`, repite los pasos
10 a 12. Con `fase = "PUBLICANDO"`, **revierte** cada entrada, de la última a la primera:

| Situación encontrada | Acción |
|---|---|
| Existe `_respaldo/<lote_id>/<entrada>` | Lo nuevo, si ya era visible, vuelve al staging; el respaldo vuelve a la ruta final |
| No hay respaldo y la entrada es `nueva` | Lo nuevo, si ya era visible, vuelve al staging |
| No hay respaldo y la entrada no es `nueva` | La falla fue antes de mover esa entrada: la ruta final sigue intacta, no se hace nada |

Después, todavía con las consultas bloqueadas:

1. Particiones del metastore iguales a las del disco y `REFRESH TABLE` de cada tabla del diario.
2. `REVERTIDA` en `etl_publicacion` y `PENDIENTE` en `etl_lote`. Un lote que se estaba reprocesando conserva su
   `APLICADO`: sus datos siguen publicados.
3. `estado_capa = 'DISPONIBLE'` con la última carga anterior. Si no había ninguna, la tabla queda vacía.
4. Borrar el respaldo y, al final, el diario.

El lote sigue listo en la zona cruda, así que la misma ejecución del DAG lo vuelve a aplicar. En un reintento de
`publicar` ni siquiera se repite `transformar`: el staging quedó entero. Como la aplicación es idempotente, el resultado
es el mismo que si nunca hubiera fallado.

**Por qué revertir y no completar** una publicación a medias. Para revertir basta el respaldo, que se creó con un
`rename` atómico: es exactamente lo que había. Para completar habría que confiar en que lo que falló no vuelva a fallar,
con las consultas bloqueadas mientras tanto. Revertir deja siempre un estado que ya estuvo publicado y validado.

**Casos borde:**

- **Falla durante la propia recuperación:** cada acción es idempotente (si el respaldo ya se restauró, no existe y no
  se hace nada), así que la recuperación se puede repetir hasta terminar.
- **Ejecuciones solapadas:** el DAG tiene `max_active_runs = 1`, y un diario presente impide empezar otra publicación
  sin pasar antes por la recuperación.

El OLTP no se entera de nada de esto: la publicación y la recuperación solo tocan el volumen del warehouse, y las
reservas siguen funcionando (E2-8 permite bloquear las consultas analíticas, nunca el OLTP).

## 7. Cómo se prueba (CA4)

El job de publicación lee una variable de entorno de prueba, `FALLAR_TRAS_ENTRADA=<n>`, que lo hace terminar con error
justo después de mover la entrada número `n` del diario (paso 6). Solo existe para las pruebas.

**Automáticas**, sin metastore ([test_publicacion.py](../../analitica/etl/tests/test_publicacion.py), parte de
`pruebas-etl`):

| Prueba | Qué verifica |
|---|---|
| `test_publicar_el_lote_2` | Bloqueado desde antes del intercambio hasta después del `REFRESH`; conteos de 4.5; tablas de control |
| `test_una_falla_a_mitad_se_revierte` | Falla tras la primera y tras la última entrada: queda bloqueado, y al recuperar los archivos son **los mismos bytes** |
| `test_el_reintento_de_publicar_*`, `test_una_falla_en_la_carga_inicial_*` | Reintento de Airflow; entradas `nueva = true` |
| `test_una_falla_despues_de_completar_no_revierte` | Pasado el punto sin retorno, la recuperación termina |
| `test_la_validacion_detecta_cada_regla`, `test_no_se_publica_*` | Cada regla del contrato 2; sin validar no se publica |
| `test_comandos`, `test_sin_nada_que_hacer_*` | La interfaz del DAG |

**De punta a punta**, con el metastore, el Thrift Server y Superset: [test_recuperacion.py](../../analitica/e2e/test_recuperacion.py)
(CA4, en `pruebas-e2e`). Sobre los lotes de control publica un lote con una cita nueva en noviembre, en diciembre y en
enero (partición nueva), y lo interrumpe tres veces:

| Interrupción | Mientras tanto | Después |
|---|---|---|
| `transformar` muerto con SIGKILL a mitad del staging | Nada visible cambió | El reintento empieza de cero: cada partición preparada tiene lo que ya tenía más su cita nueva |
| `publicar` falla tras la entrada 1 (noviembre reemplazado, diciembre no) | Las cuatro consultas Spark SQL y los gráficos de Superset dan cero filas; la última carga dice "En actualizacion" | `recuperar`: Spark SQL y Superset responden exactamente lo mismo que antes, con las mismas particiones en el metastore |
| `publicar` falla tras la entrada 3 (enero, `nueva`, ya visible) | Ídem | Ídem; enero desaparece |

Al final el reintento de `publicar`, sin repetir `transformar` ni `validar`, publica el lote una vez: ninguna cita de
antes desaparece y las tres nuevas aparecen una sola vez.

**Para repetirlo a mano** (por ejemplo en la defensa), en `airflow-scheduler` con los lotes de control en la zona cruda:

```bash
python -m etl transformar --lotes L20261125T000000Z     # y validar, publicar
python -m etl transformar --lotes L20261220T000000Z     # y validar
FALLAR_TRAS_ENTRADA=1 python -m etl publicar --lotes L20261220T000000Z     # las consultas quedan sin filas
python -m etl recuperar                                                    # vuelven las del lote 1 (9 y 4 citas)
```
