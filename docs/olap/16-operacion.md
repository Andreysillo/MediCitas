# Operación de la Etapa 2: versiones, cuentas y comandos

Para quien opera la Etapa 2: con qué versiones y cuentas, y los comandos para correr el DAG, generar datos, consultar
el warehouse, probar y limpiar. La memoria que pide cada contenedor está en el
[README](../../README.md#requisitos-de-ram-y-lo-que-piden-los-contenedores).

## Versiones y puertos

| Pieza | Versión | Puerto en el equipo |
|---|---|---|
| Airflow (LocalExecutor), interfaz web | 2.10.5, Python 3.12 | `127.0.0.1:${PUERTO_AIRFLOW}` (8090) |
| Spark (jobs en modo local y Thrift Server) | 3.5.5 (PySpark), Java 17 | ninguno: el Thrift Server solo lo ven Superset y el ETL |
| Hive Metastore | 3.1.3, catálogo en PostgreSQL | ninguno |
| Superset | 4.1.2, con pyhive 0.7.0 | `127.0.0.1:${PUERTO_SUPERSET}` (8088) |
| PostgreSQL de metadatos (`db-analitica`: Airflow, Metastore, Superset) | 16.15 | ninguno |

Los puertos de la Etapa 1 siguen igual: 8080 (web), 8081 (Keycloak) y `127.0.0.1:5423` (base del OLTP).

## Cuentas

| Dónde | Usuario | Contraseña (`.env`) | Qué puede |
|---|---|---|---|
| Airflow, http://localhost:8090 | `admin` | `AIRFLOW_ADMIN_PASSWORD` | Todo: herramienta del evaluador |
| Superset, http://localhost:8088 | `admin` | `SUPERSET_ADMIN_PASSWORD` | Todo: herramienta del evaluador |
| Superset | `san-rafael-admin`, `del-valle-admin`, `los-robles-admin` (y `norte-admin`, `sur-admin`, `andina-admin` del conjunto de control) | `SUPERSET_CLINICAS_PASSWORD` | Solo el dashboard, solo su clínica. Sin SQL Lab ni edición |

## Comandos

Todos con la pila levantada.

**Carga inicial y DAG.** El DAG `medicitas_etl` corre cada hora una vez despausado, y también a mano. La primera
ejecución hace la **carga histórica**: sin punto de control, el extractor toma un lote `INICIAL` con todo el OLTP; las
siguientes traen solo lo que cambió.

```bash
docker compose exec airflow-scheduler airflow dags unpause medicitas_etl    # programado: cada hora
docker compose exec airflow-scheduler airflow dags trigger medicitas_etl    # una ejecución ya
# Reaplicar lotes que ya existen, sin extraer (control, reproceso de un periodo):
docker compose exec airflow-scheduler airflow dags trigger medicitas_etl --conf '{"extraer": false, "lotes": ["L20261201T191454Z"]}'
docker compose exec airflow-scheduler airflow dags trigger medicitas_etl --conf '{"extraer": false, "desde": "2026-12-01", "hasta": "2026-12-31"}'
```

El DAG arranca pausado: una ejecución disparada con `trigger` espera en cola hasta que se despausa. Lo mismo se puede
hacer desde la interfaz de Airflow ("Trigger DAG w/ config"). Despausarlo también lanza enseguida la ejecución programada
de la última hora, que extrae del OLTP. Para correr **una sola vez sin despausarlo**, por ejemplo para aplicar la carga
histórica:

```bash
docker compose exec airflow-scheduler airflow dags test medicitas_etl -c '{"extraer": false, "lotes": ["L20261201T191454Z"]}'
```

Así se aplicó la carga histórica de este repositorio: el corte y los conteos están en
[02-estrategia-corte.md](02-estrategia-corte.md#la-carga-histórica-de-este-repositorio). Cada tarea deja en su log una línea JSON con lo leído,
válido, rechazado y aplicado.

**Ver el punto de control de la extracción:**

```bash
docker compose exec airflow-scheduler cat /data/control/extraccion_checkpoint.json
```

**Generar datos:**
- Conjunto de control (3 lotes escritos a mano, con todos los casos especiales):
  `python analitica/conjunto_control/generar_control.py <carpeta>` ([04](04-conjunto-control.md)).
- Conjunto de rendimiento (volumen y semilla ajustables), en `/data/rendimiento`, aparte de los datos reales
  ([08](08-rendimiento.md)):

```bash
docker compose exec airflow-scheduler python /opt/analitica/rendimiento/generar_rendimiento.py --citas 300000 --semilla 2026
```

**Consultar el warehouse en Spark SQL**, sin Superset:

```bash
# Registrar las tablas en Hive Metastore (cada publicación ya lo hace; sirve antes de la primera carga):
docker compose exec airflow-scheduler python -m etl registrar
docker compose exec -T spark-thrift beeline -u jdbc:hive2://localhost:10000 -e "SHOW TABLES IN medicitas_dw"
# Un indicador, por clínica y periodo (los cuatro y sus variables: docs/olap/11-indicadores.md):
docker compose exec -T spark-thrift beeline -u jdbc:hive2://localhost:10000 --silent=true --hivevar clinica=todas --hivevar desde=2026-11 --hivevar hasta=2026-12 --hivevar desglose=total -f /opt/analitica/spark/consultas/b_ausentismo.sql
```

**Comprobar que las piezas se hablan.** Spark registra una tabla en el Metastore y el Thrift Server la consulta:

```bash
docker compose exec airflow-scheduler python /opt/analitica/spark/humo_entorno.py
```

**Repetir el experimento de optimización (E2-12)**, en un contenedor aparte, con la pila apagada para no meter ruido
(~30 min con 5 repeticiones). Deja cada corrida en `docs/olap/experimento/resultados.json`
([13](13-optimizacion.md)):

```bash
docker compose run --rm --entrypoint python -v ./docs/olap/experimento:/resultados pruebas-rendimiento /opt/analitica/experimento/medir.py --repeticiones 5 --salida /resultados
```

**Pruebas.** `.\scripts\pruebas.ps1` (o `bash scripts/pruebas.sh`) también corre las de la Etapa 2: extractor, DAG, ETL y generador.
Cada grupo por separado: `docker compose --profile pruebas run --rm pruebas-extraccion` (o `pruebas-dags`,
`pruebas-etl`, `pruebas-rendimiento`).

**Pruebas de punta a punta** (aplican los lotes de control con el DAG real y revisan el warehouse y Superset):

```powershell
.\scripts\olap\pruebas-e2e.ps1              # o: bash scripts/olap/pruebas-e2e.sh
.\scripts\olap\pruebas-e2e.ps1 -Conservar   # deja la pila de pruebas encendida para mirarla (Superset en http://localhost:18088)
```

Corren en una **pila desechable**: otro proyecto de compose (`medicitas-pruebas`) con volúmenes propios y el warehouse
vacío, que se borra al terminar.
- El script detiene la pila principal mientras tanto, porque no caben dos en 5 GB, y la vuelve a encender al final.
  Sus datos no se tocan.
- Las pruebas se niegan a correr fuera de esa pila, porque modifican el warehouse.
- En la pila de pruebas el DAG no tiene programación: solo corren las ejecuciones que lanza cada prueba.
- Cubren CA1 a CA7 ([analitica/e2e/](../../analitica/e2e/)). Qué hace cada archivo y qué verifica está en la
  [matriz requisito–prueba–evidencia](12-matriz-trazabilidad.md#2-criterios-de-aceptación).
- La prueba de CA1 reinicia servicios entre dos fases, así que solo corre con la suite completa (sin argumentos para
  pytest). La del desenlace de CA2 se salta si no hay una cita de hoy que ya empezó: antes de las 7:00 de Costa Rica o en fin
  de semana (la semilla no agenda citas sábado ni domingo).
- Todo tarda unos 25 minutos (24 min la última vez, el 2026-12-06).

**Limpiar:**
- `docker compose down` apaga todo y **conserva** los datos.
- `docker compose down -v` borra **todos** los volúmenes: la base del OLTP, los lotes crudos y el punto de control, el
  warehouse, el catálogo del Metastore y los metadatos de Airflow y Superset. Al volver a levantar, Superset y sus
  cuentas se recrean solos, y la siguiente ejecución del DAG vuelve a hacer la carga inicial.

## Qué persiste

| Volumen | Qué guarda |
|---|---|
| `datos_postgres` | El OLTP |
| `datos_analitica` (montado en `/data` en todos los contenedores de la analítica) | Lotes crudos y manifiestos, punto de control, warehouse Parquet |
| `datos_analitica_meta` | `db-analitica`: metadatos de Airflow, catálogo del Hive Metastore y metadatos de Superset |
| `airflow_logs` | Los logs de cada tarea del DAG |
