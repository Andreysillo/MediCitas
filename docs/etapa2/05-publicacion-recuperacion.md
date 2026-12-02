# Protocolo de publicación y recuperación de particiones (E2-8, CA4)

Este documento define cómo el ETL hace visibles los cambios de un lote en el warehouse sin exponer resultados parciales,
y cómo se vuelve a un estado completo si algo falla a mitad. Las rutas y tablas están en el
[contrato 2](03-contrato-warehouse.md).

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
[07-transformacion.md](07-transformacion.md), sección 9). Es la que la publicación copia al diario.

## 3. El diario de publicación

La fuente de verdad de una publicación en curso es un archivo JSON, no una tabla:

```
/data/control/publicacion_en_curso.json
```

```json
{
  "lote_id": "L20261220T000000Z",
  "fase": "PUBLICANDO",
  "particiones": [
    { "tabla": "fact_cita", "particion": "anio_mes_atencion=2026-11", "nueva": false },
    { "tabla": "fact_cita", "particion": "anio_mes_atencion=2026-12", "nueva": false },
    { "tabla": "dim_profesional", "particion": null, "nueva": false }
  ]
}
```

- Se escribe siempre con archivo temporal y renombrado, así que nunca queda a medias.
- `nueva = true` marca una partición que no existía antes: revertirla es borrarla, porque no hay respaldo.
- Se usa un archivo porque un `rename` es atómico y escribir una tabla Parquet no: la recuperación tiene que poder
  confiar en lo que lee, incluso justo después de una falla.

## 4. Bloqueo de las consultas

Superset consulta **datasets virtuales**, nunca las tablas base, y cada dataset incluye la condición de capa
disponible:

```sql
SELECT f.*
FROM medicitas_dw.fact_cita f
CROSS JOIN (SELECT 1 FROM medicitas_dw.etl_ultima_carga WHERE estado_capa = 'DISPONIBLE') disponible
```

- Mientras `estado_capa = 'PUBLICANDO'`, los datasets no devuelven filas.
- Si `etl_ultima_carga` quedara vacía o dañada por una falla al escribirla, tampoco devuelven filas. **Falla hacia el
  lado seguro**: es preferible un dashboard vacío a uno con medio lote.
- El dashboard incluye un gráfico, fuera de ese bloqueo, que muestra `estado_capa` y `completada_en`, para que se vea
  "Capa en actualización" y no un tablero vacío sin explicación.
- Las cuentas de clínica no tienen SQL Lab ni acceso a las tablas base (E2-10), así que no pueden saltarse el bloqueo.

**Caché de Superset.** Durante la publicación, lo que esté en caché es el resultado completo **anterior**, no un
resultado parcial. Al terminar la publicación, el DAG invalida la caché de los datasets (API de Superset) para que la
siguiente consulta lea la carga nueva. Además, los gráficos tienen un `cache_timeout` corto como red de seguridad.
Ambas cosas se documentan en el README del dashboard.

## 5. Publicación paso a paso

| # | Paso | Si falla aquí |
|---|---|---|
| 1 | Calcular las particiones afectadas (sección 2) | Nada visible cambió; se reintenta |
| 2 | Escribir las particiones nuevas y las dimensiones en `_staging/<lote_id>/` | Nada visible cambió; el staging se descarta |
| 3 | **Validar el staging**: unicidad, referencias, obligatorios, banderas y conservación (contrato 2, sección 5) | La tarea de validación falla; nada visible cambió |
| 4 | Escribir el diario con `fase = "PUBLICANDO"` | Si no se escribió, nada cambió. Si se escribió, la recuperación revierte (no hay nada que revertir) |
| 5 | Poner `estado_capa = 'PUBLICANDO'` en `etl_ultima_carga` | Las consultas ya están bloqueadas o la tabla quedó vacía: bloqueadas igual |
| 6 | Por cada entrada del diario: renombrar la actual a `_respaldo/<lote_id>/…` y luego el staging a la ruta final | **Estado mixto**: lo resuelve la recuperación (sección 6) |
| 7 | En el metastore: `ALTER TABLE ... ADD IF NOT EXISTS PARTITION` para las particiones nuevas y `DROP IF EXISTS PARTITION` para las que quedaron vacías | Ídem |
| 8 | `REFRESH TABLE` de cada tabla tocada, **en el Spark Thrift Server** (ver nota) | Ídem |
| 9 | Registrar `PUBLICADA` en `etl_publicacion` y `APLICADO` en `etl_lote` | Ídem |
| 10 | Poner `estado_capa = 'DISPONIBLE'`, `ultimo_lote_id` y `completada_en` | Ídem |
| 11 | Borrar el diario | La recuperación encuentra un diario de una publicación ya completa (ver sección 6) |
| 12 | Invalidar la caché de Superset y borrar `_respaldo/<lote_id>/` y `_staging/<lote_id>/` | No afecta la corrección; se limpia en la siguiente ejecución |

**Nota sobre `REFRESH TABLE`.** El Thrift Server es un proceso Spark separado de los jobs y guarda en memoria la lista
de archivos de cada tabla. Si no se refresca, puede seguir leyendo los archivos viejos (o fallar porque ya no existen)
después de un intercambio de directorios. El DAG ejecuta el `REFRESH` contra el Thrift Server, no solo en la sesión del
job, tanto al publicar como al revertir.

## 6. Recuperación

Es la **primera tarea de cada ejecución del DAG**. Si no existe el diario, no hace nada. Si existe:

**Revertir**, no completar. Para cada entrada del diario:

| Situación encontrada | Acción |
|---|---|
| Existe `_respaldo/<lote_id>/<entrada>` | Borrar la ruta final si existe y renombrar el respaldo a la ruta final |
| No hay respaldo y la entrada es `nueva` | Borrar la ruta final si existe y `ALTER TABLE ... DROP IF EXISTS PARTITION` |
| No hay respaldo y la entrada no es `nueva` | La falla fue antes de mover esa entrada: la ruta final sigue intacta, no se hace nada |

Después:

1. `REFRESH TABLE` de cada tabla del diario en el Thrift Server.
2. Registrar `REVERTIDA` en `etl_publicacion` y dejar el lote en `PENDIENTE` en `etl_lote`.
3. Poner `estado_capa = 'DISPONIBLE'` con el `ultimo_lote_id` anterior.
4. Borrar el staging y el diario.

El lote sigue listo en la zona cruda, así que el mismo DAG lo vuelve a aplicar enseguida. Como la aplicación es
idempotente, el resultado es el mismo que si nunca hubiera fallado.

**Por qué revertir y no completar.** Para revertir basta el respaldo, que se creó con un `rename` atómico: es una copia
exacta de lo que había. Para completar habría que confiar en un staging que pudo haberse movido a medias. Revertir
deja siempre un estado que ya estuvo publicado y validado.

**Casos borde:**

- **Falla durante la propia recuperación:** cada acción es idempotente (si el respaldo ya se restauró, no existe y no
  se hace nada), así que la recuperación se puede repetir hasta terminar.
- **Diario de una publicación ya completa** (falla en el paso 11): `etl_lote` dice `APLICADO`. En ese caso la
  recuperación no revierte; solo borra el diario y limpia `_respaldo` y `_staging`.
- **Ejecuciones solapadas:** el DAG tiene `max_active_runs = 1`, y un diario presente impide empezar otra publicación
  sin pasar antes por la recuperación.

El OLTP no se entera de nada de esto: la publicación y la recuperación solo tocan el volumen del warehouse, y las
reservas siguen funcionando (E2-8 permite bloquear las consultas analíticas, nunca el OLTP).

## 7. Cómo se prueba (CA4)

El job de publicación lee una variable de entorno de prueba, `FALLAR_TRAS_ENTRADA=<n>`, que lo hace terminar con error
justo después de mover la entrada número `n` del diario (paso 6). Solo existe para las pruebas.

Prueba de falla en la publicación, con el [conjunto de control](04-conjunto-control.md):

1. Aplicar el lote 1. Guardar los conteos por partición y los indicadores (sección 4.3 del conjunto de control).
2. Aplicar el lote 2 con `FALLAR_TRAS_ENTRADA=1`: noviembre queda reemplazado y diciembre no.
3. Verificar que los datasets de Superset y una consulta por el Thrift Server con el mismo filtro **no devuelven
   filas**, y que `estado_capa = 'PUBLICANDO'`.
4. Ejecutar la recuperación. Verificar que los conteos y los indicadores son **idénticos** a los del paso 1, y que no
   desapareció ninguna cita del lote 1.
5. Volver a ejecutar el DAG sin la variable. Verificar que los resultados coinciden con la sección 4.2 del conjunto
   de control.
6. Repetir el paso 2 con una partición nueva (por ejemplo, una cita de enero) para cubrir el caso `nueva = true`.
