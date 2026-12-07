# DAG de Airflow e interfaz de los jobs (E2-6)

Este documento define cómo Airflow coordina el pipeline y **cómo llama a los jobs de Spark**. Es el contrato entre el
DAG (Persona A) y el ETL (Persona B), igual que los contratos 1 y 2: mientras los dos lo respeten, cada lado se
construye y se prueba por separado. Un cambio aquí se acuerda entre ambos.

## 1. Forma del DAG

DAG `medicitas_etl`, en [analitica/dags/medicitas_etl.py](../../analitica/dags/medicitas_etl.py):

```mermaid
flowchart LR
    recuperar --> elegir_lotes
    extraer --> elegir_lotes
    elegir_lotes --> transformar --> validar --> publicar --> invalidar_cache
```

| Tarea | Dueño | Qué hace | Comando |
|---|---|---|---|
| `recuperar` | B | Si una publicación anterior quedó a medias, la revierte ([05](05-publicacion-recuperacion.md), sección 6) | `python -m etl recuperar` |
| `extraer` | A | Produce un lote crudo nuevo ([02](02-estrategia-corte.md)). Con `extraer = false` no hace nada | `python -m extraccion` |
| `elegir_lotes` | A | Decide qué lotes se aplican, según los parámetros (sección 3) | (Python, dentro de Airflow) |
| `transformar` | B | Lee los lotes, valida campos, manda a cuarentena, deduplica por versión y prepara el staging | `python -m etl transformar ...` |
| `validar` | B | Comprueba la integridad del staging ([03](03-contrato-warehouse.md), sección 5) antes de tocar lo visible | `python -m etl validar --lotes ...` |
| `publicar` | B | Intercambia las particiones, actualiza el catálogo y vuelve a habilitar las consultas ([05](05-publicacion-recuperacion.md)) | `python -m etl publicar --lotes ...` |
| `invalidar_cache` | A | Borra la caché de Superset de los datasets del dashboard, para que la siguiente consulta lea la carga nueva ([10](10-superset.md), sección 5) | (Python, `cache_superset.py`) |

`recuperar` y `extraer` no dependen entre sí y corren en paralelo: la recuperación solo toca el warehouse y la
extracción solo lee el OLTP. Así, un problema en el warehouse no frena la extracción (extraer y aplicar son estados
distintos, como pide E2-2), y nada se aplica hasta que las dos terminaron bien.

`invalidar_cache` va al final y solo después de publicar: invalidar antes dejaría que la siguiente consulta guardara
otra vez lo viejo. Si Superset no responde, la tarea queda en rojo para que se vea, pero los datos ya están publicados y
la caché vence sola en 10 minutos.

## 2. Qué lotes aplica cada ejecución

**Todos los lotes listos que aún no se aplicaron, juntos, en un solo paso.** Es seguro por la misma razón que hace
idempotente al ETL: con varios lotes a la vez, de cada cita gana la versión mayor, igual que si se aplicaran uno por
uno; y de cada dimensión, la instantánea del lote más reciente. Si una ejecución falla, la siguiente se pone al día
sola, sin que nadie tenga que reaplicar a mano los lotes atrasados.

Alternativa descartada: un lote por ejecución. Si una ejecución falla, cada ejecución siguiente extrae uno nuevo y
aplica uno viejo, así que el atraso nunca baja.

## 3. Parámetros (ejecución manual)

| Parámetro | Por defecto | Efecto |
|---|---|---|
| `extraer` | `true` | `false`: no extrae; solo aplica lotes que ya existen (los de control, o un reproceso) |
| `lotes` | `[]` | Lista explícita de lotes, por ejemplo `["L20261220T000000Z"]`. Se aplican **aunque ya se hayan aplicado**: así se demuestra que repetir un lote no cambia nada (CA3) |
| `desde`, `hasta` | `null` | Fechas `AAAA-MM-DD`. Reaplica todos los lotes cuyo corte (en UTC, el que lleva el nombre del lote) cae en ese periodo, ambos días incluidos |

`lotes` y `desde`/`hasta` no se combinan: pedir las dos cosas es un error. Sin ninguno, se aplican los pendientes. Un
lote pedido que no existe o no está listo también es un error, y `elegir_lotes` falla antes de que Spark arranque.

Reprocesar un periodo sin editar código (E2-6):

```bash
docker compose exec airflow-scheduler airflow dags trigger medicitas_etl \
    --conf '{"extraer": false, "desde": "2026-12-01", "hasta": "2026-12-07"}'
```

También desde la interfaz web: *Trigger DAG w/ config*.

## 4. Interfaz de los jobs (lo que el ETL de B debe cumplir)

Los cuatro comandos de B corren **dentro del contenedor de Airflow**, con Spark en modo local:

```
python -m etl recuperar
python -m etl transformar --pendientes
python -m etl transformar --lotes "L1,L2,..."
python -m etl validar     --lotes "L1,L2,..."
python -m etl publicar    --lotes "L1,L2,..."
```

- **El paquete `etl`** vive en `analitica/etl/` y es importable porque esa carpeta está en el `PYTHONPATH` del
  contenedor (por ejemplo `analitica/etl/etl/__main__.py`).
- **`--pendientes`**: los lotes listos que `etl_lote` todavía no registra como aplicados, en orden de corte. Solo lo
  resuelve `transformar`, que es quien lee `etl_lote`.
- **`--lotes ""`** (lista vacía): no hay nada que hacer. El job termina bien sin tocar nada.
- **Código de salida.** `0` si la fase terminó bien; cualquier otro valor marca la tarea como fallida y detiene las
  siguientes. No usar `99`: Airflow lo interpreta como "omitir la tarea".
- **Salida.** La **última línea de stdout** es un objeto JSON con el resultado de la fase, **en una sola línea** (sin
  `indent`: Airflow solo guarda la última línea); Airflow la guarda y la pasa a la tarea siguiente. Airflow junta stderr con stdout, así que nada puede escribir
  sin salto de línea: por eso la barra de progreso de Spark, que se redibuja con `\r`, está apagada
  (`spark.ui.showConsoleProgress false` en `analitica/spark/spark-defaults.conf`). Con ella, el JSON quedaba pegado
  detrás de la barra y `validar` no podía leer los lotes.

  | Fase | Campos mínimos |
  |---|---|
  | `recuperar` | `estado`, `accion` (`NADA`, `REVERTIDA` o `COMPLETADA`) |
  | `transformar` | `estado`, `lotes` (la lista **resuelta**, también con `--pendientes`), `leidos`, `validos`, `rechazados` |
  | `validar` | `estado`, `lotes` |
  | `publicar` | `estado`, `lotes`, `aplicados`, `particiones` |

  Las tareas `validar` y `publicar` reciben la lista que devolvió `transformar`, no la de los parámetros.
- **Reintentos.** Airflow reintenta una fase que falla. Cada fase debe poder repetirse desde cero: por ejemplo,
  `transformar` descarta el staging de un intento anterior antes de empezar.
- **Entorno.** `DATA_ROOT=/data` (el volumen compartido) y la sesión de Spark en UTC (contrato 2). Lo que el ETL
  necesite además se agrega aquí. La dirección del Thrift Server sale de `spark-defaults.conf` ([09](09-entorno.md), sección 7).

## 5. Ejecución, concurrencia y fallas

- **Programado y manual.** Corre cada hora (`@hourly`) y se puede lanzar a mano. Arranca **pausado**: el enunciado no
  pide extraer al levantar el sistema (E2-11), y se activa con `airflow dags unpause medicitas_etl` o desde la web.
  La programación sale de `MEDICITAS_DAG_PROGRAMACION` (por defecto `@hourly`). La pila de pruebas de punta a punta
  la pone en `ninguna`: al despausar el DAG, Airflow lanzaría enseguida una ejecución programada que extrae del OLTP y
  ensuciaría las pruebas, que solo usan ejecuciones manuales (`scripts/olap/pruebas-e2e.ps1`).
- **Sin solapes.** `max_active_runs = 1` y `catchup = False`: nunca dos ejecuciones a la vez, y al activarlo no se
  ponen al día las horas que estuvo apagado (cada ejecución ya aplica todo lo pendiente).
- **Reintentos.** Dos por tarea, a los 30 s. Cubren, por ejemplo, la pausa que no llegó en 2 s
  ([02](02-estrategia-corte.md), sección 5). `elegir_lotes` no reintenta: si los parámetros están mal, repetir no los arregla.
- **Límite de tiempo.** 30 min por tarea: una tarea colgada termina en falla en vez de retener la ejecución.
- **Una falla se ve.** Si una tarea falla tras sus reintentos, queda en rojo y las siguientes quedan como
  `upstream_failed`: nunca aparentan éxito.
- **Métricas.** Cada tarea deja su línea JSON en el log y en XCom. La extracción registra lotes, conteos, duración de
  la pausa y duración total; el ETL guarda leídos, válidos, rechazados y aplicados en `etl_lote`. Los logs de las
  tareas viven en un volumen (`airflow_logs`), así que sobreviven a un reinicio.

## 6. Infraestructura

| Pieza | Qué es |
|---|---|
| Imagen `analitica/airflow/` | Airflow 2.10.5 (Python 3.12) + Java 17 + PySpark 3.5.5 + psycopg. Spark corre en modo local dentro de las tareas: no hay clúster |
| `airflow-scheduler` | Programa y **ejecuta** las tareas (`LocalExecutor`). Es donde corren Spark y el extractor |
| `airflow-webserver` | La interfaz web, solo en `127.0.0.1:${PUERTO_AIRFLOW}` (8090): una herramienta del evaluador, no de usuarios finales |
| `airflow-init` | Trabajo de una vez: migra la base de Airflow y crea el usuario administrador del `.env` |
| `db-analitica` | PostgreSQL **aparte** del OLTP, para los metadatos de la analítica: bases `airflow`, `superset` y `metastore`. Sin puerto publicado |
| `preparar-analitica` | Trabajo de una vez: crea en `db-analitica` el rol y la base de cada herramienta, con la contraseña del `.env` |

- El código no se copia a la imagen: `analitica/` se monta de solo lectura en `/opt/analitica`, así el DAG, el
  extractor y el ETL que corren son siempre los del repositorio.
- Todo lo que escribe en `/data` corre con el mismo usuario (uid 50000, el de Airflow), incluido el extractor cuando
  se lanza aparte con `docker compose run --rm extractor`.
- Por qué Spark dentro de Airflow y no en otro contenedor: el enunciado pide Spark en modo local, sin clúster. Lanzar
  un contenedor por tarea exigiría darle a Airflow el socket de Docker, que equivale a ser root en la máquina.
- Por qué un PostgreSQL aparte: si la analítica se satura o se cae, las reservas siguen; y al revés.

## 7. Pruebas

`docker compose --profile pruebas run --rm pruebas-dags` (también desde `scripts/pruebas.ps1` y `scripts/pruebas.sh`):

- El DAG carga sin errores, con las tareas y dependencias de la sección 1.
- Una sola ejecución activa, sin `catchup`, con reintentos y límite de tiempo.
- Los comandos que se generan para cada parámetro: `extraer = false`, la lista de lotes que pasa de `transformar` a
  `validar` y `publicar`.
- `elegir_lotes`: pendientes, lista explícita, periodo, lote inexistente, parámetros contradictorios.
