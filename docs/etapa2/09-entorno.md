# Entorno analítico: Hive Metastore, Spark Thrift Server y Superset

El enunciado prometía un entorno Docker base, pero no llegó, así que lo armamos con las mismas piezas. Todo levanta con
el mismo comando que la Etapa 1:

```bash
docker compose up --build -d
```

## 1. Las piezas

```
                    registra tablas y particiones                    consulta en Spark SQL
  ETL (Spark, dentro  ─────────────────────────►  Hive Metastore  ◄─────────────────────  Spark Thrift Server
  de airflow-scheduler)                           (catálogo en                            (protocolo HiveServer2)
        │                                          db-analitica)                                  ▲
        │ escribe Parquet                                                                         │ pyhive
        ▼                                                                                         │
  /data/warehouse  (volumen datos_analitica, el mismo en los tres) ◄──── lee Parquet ─────────  Superset
```

| Servicio | Imagen | Puerto hacia afuera | Límite de memoria | Para qué |
|---|---|---|---|---|
| `hive-metastore` | `apache/hive:3.1.3` + controlador de Postgres 42.7.4 | ninguno | 512 MB (JVM de 256 MB) | El catálogo: qué tablas hay, sus columnas, su carpeta y sus particiones |
| `spark-thrift` | la de Airflow (`medicitas-airflow`) | ninguno | 1 GB (driver de 640 MB) | Spark SQL para Superset y para el `REFRESH TABLE` de la publicación |
| `registrar-warehouse` | la de Airflow | — | 1,5 GB | Una vez, en cada `up`: `python -m etl registrar` crea en el catálogo las tablas que falten (vacías en una instalación nueva). Así el dashboard muestra "sin datos" antes de la primera carga, no un error. `superset` espera a que termine |
| `superset-init` | `apache/superset:4.1.2` + psycopg2 + pyhive | — | 768 MB | Una vez: migra su base, crea el `admin` del `.env` y los roles base |
| `superset` | la misma | `127.0.0.1:8088` | 768 MB | El dashboard |

Cada herramienta tiene su propia base en `db-analitica` (`airflow`, `metastore` y `superset`), con su propio usuario.
`preparar-analitica` las crea y le quita a `PUBLIC` el permiso de conectarse: la cuenta de Superset no puede abrir el
catálogo, ni al revés.

## 2. Versiones y por qué

| Pieza | Versión | Motivo |
|---|---|---|
| Spark (ETL y Thrift Server) | 3.5.5 | La misma en los dos: el Thrift Server usa los jars que ya trae PySpark, así que no hay dos Spark que puedan diferir |
| Hive Metastore | 3.1.3 | La más nueva que Spark 3.5 soporta oficialmente. Spark le habla por Thrift con su cliente de Hive incorporado (2.3.9) |
| Controlador JDBC de Postgres en el metastore | 42.7.4 | El de la imagen (9.4) no sabe autenticarse con SCRAM, el método por defecto de Postgres 16 |
| Superset | 4.1.2 | Versión estable. La imagen oficial viene sin controladores: se agregan `psycopg2-binary` 2.9.10 (sus metadatos) y `pyhive[hive_pure_sasl]` 0.7.0 (Thrift Server, SASL en Python puro: no hay que compilar nada) |
| pyhive en la imagen de Airflow | 0.7.0 | La publicación manda `REFRESH TABLE` al Thrift Server ([05](05-publicacion-recuperacion.md), paso 8) |

**Por qué el Thrift Server usa la imagen de Airflow.** Esa imagen ya tiene Java 17 y PySpark 3.5.5, y PySpark ya trae
el jar del Thrift Server (`spark-hive-thriftserver_2.12-3.5.5.jar`). Una imagen aparte (`apache/spark`) habría sumado
casi 1 GB de disco y una segunda copia de Spark que podría quedar en otra versión.

**El arranque del metastore.** El script de la imagen crea el esquema del catálogo cada vez que arranca, y falla si ya
existe: un reinicio lo habría tumbado. [`analitica/metastore/iniciar.sh`](../../analitica/metastore/iniciar.sh) lo crea
solo si `schematool -info` no lo encuentra. Corre como uid 50000, el dueño de `/data`, porque el metastore crea las
carpetas de las bases y particiones que se registran.

## 3. Configuración compartida

[`analitica/spark/spark-defaults.conf`](../../analitica/spark/spark-defaults.conf) la leen los procesos con
`SPARK_CONF_DIR=/opt/analitica/spark`, que son **solo** `airflow-scheduler` (los jobs del DAG), `registrar-warehouse` y
`spark-thrift`:

| Clave | Valor | Por qué |
|---|---|---|
| `spark.sql.session.timeZone` | `UTC` | El Thrift Server muestra los instantes igual que los escribió el ETL (contrato 2) |
| `spark.hadoop.hive.metastore.uris` | `thrift://hive-metastore:9083` | El catálogo. Se usa solo si la sesión llama a `enableHiveSupport()` |
| `spark.sql.warehouse.dir` | `/data/warehouse` | Las mismas rutas en todos los contenedores |
| `spark.driver.memory` | `768m` | Sección 5 |
| `spark.ui.showConsoleProgress` | `false` | La barra de progreso se dibuja sin salto de línea y Airflow junta stderr con stdout: tapaba el JSON de la última línea ([06](06-dag.md), sección 4) |

**Las pruebas no la leen**, así que nunca registran tablas en el catálogo real.

## 4. Seguridad

- **El Thrift Server y el metastore no tienen puerto hacia afuera.** Solo los alcanzan los contenedores de la red
  interna. Si el Thrift Server tuviera puerto, cualquiera podría consultar el warehouse saltándose los roles y el RLS de
  Superset. Para consultar a mano: `docker compose exec spark-thrift beeline -u jdbc:hive2://localhost:10000`.
- Superset y Airflow escuchan solo en `127.0.0.1`.
- Todas las contraseñas y la llave de Superset vienen del `.env` (`METASTORE_DB_PASSWORD`, `SUPERSET_DB_PASSWORD`,
  `SUPERSET_SECRET_KEY` y `SUPERSET_ADMIN_PASSWORD`). `hive-site.xml` lee la suya con `${env.METASTORE_DB_PASSWORD}`, y
  `superset_config.py` desde `os.environ`.
- Los roles por clínica, el RLS, quitar SQL Lab y la caché se agregan con la pieza de Superset.

## 5. Memoria (medido el 2026-12-03)

La máquina de desarrollo tiene 7,7 GB de RAM, y Docker (WSL) puede usar 3,7 GB más 1 GB de swap.

**En reposo**, con la Etapa 1 y toda la analítica encendidas, se usan unos 2,6 GB:

| Servicio | MB |
|---|---|
| `airflow-webserver` | 608 (con 1 proceso; con 2 eran 740) |
| `airflow-scheduler` | 452 |
| `spark-thrift` | 422 |
| `keycloak` | 324 |
| `hive-metastore` | 307 |
| `superset` | 161 |
| `db-analitica` | 98 |
| Resto de la Etapa 1 | ~120 |

**Un job de Spark suma entre 1,0 y 1,3 GB.** Eso es la JVM del driver, porque la memoria de Java no es solo el heap.

| Caso | Resultado |
|---|---|
| Carga inicial real (`L20261201T191454Z`, 1998 citas), toda la pila encendida | Bien: 54 s, 0 rechazos, 2 particiones. Pico del scheduler 1,7 GB |
| Conjunto de rendimiento (348 573 líneas), toda la pila encendida | **Falla**: la máquina virtual de Docker entera se queda sin memoria (`global_oom`), y el kernel mata la JVM del job. No es el límite del contenedor: es la suma |
| El mismo conjunto, con las interfaces apagadas | Bien: 99,6 s, 0 rechazos, 25 particiones |

Por eso:

- **El driver de los jobs queda en 768 MB** (`spark.driver.memory`). Spark escribe a disco lo que no le cabe.
- **El experimento de rendimiento (E2-12) se corre con las interfaces apagadas.** Eso también quita ruido a las
  mediciones:

  ```bash
  docker compose stop superset spark-thrift airflow-webserver keycloak
  # ... mediciones ...
  docker compose start keycloak airflow-webserver spark-thrift superset
  ```

- **En una máquina con más memoria** no hace falta: basta con darle 5 GB o más a Docker.

**Decisión final (2026-12-03): 5 GB para Docker.** Recortar no alcanzó. Con toda la pila encendida, hasta el job del
conjunto de control quedaba al límite: una vez el kernel mató su JVM, y otra vez el Thrift Server se reinició al
abrir el dashboard, con el swap lleno. En Windows se configura en `%UserProfile%\.wslconfig`, y se aplica con
`wsl --shutdown` y reabriendo Docker Desktop:

```ini
[wsl2]
memory=5GB
swap=2GB
```

| Con 5 GB + 2 GB de swap, toda la pila encendida | Resultado |
|---|---|
| Conjunto de rendimiento (348 573 líneas) | Bien: 136,5 s, pico de la JVM 1,29 GB, 0 procesos matados, 1,8 GB libres al terminar |

Así el experimento de E2-12 ya no necesita apagar las interfaces, aunque hacerlo sigue quitando ruido a las
mediciones. **Requisito declarado para el evaluador: 5 GB de RAM para Docker.**

## 6. Cómo se verifica

```bash
docker compose exec airflow-scheduler python /opt/analitica/spark/humo_entorno.py
```

[`humo_entorno.py`](../../analitica/spark/humo_entorno.py) recorre todo el camino:
1. Spark crea una base temporal con una tabla particionada.
2. La registra en el metastore.
3. Le manda `REFRESH TABLE` y una consulta por el Thrift Server con `pyhive`, el mismo cliente que Superset.
4. Comprueba la respuesta y que la zona sea UTC.
5. Al final la borra, también si algo falla.

Salida esperada: `OK: Spark registra en el metastore y el Thrift Server lo consulta en UTC`.

**Persistencia del catálogo.** Comprobado el 2026-12-03:
- Después de `docker compose restart hive-metastore spark-thrift`, la tabla seguía registrada y se podía consultar.
- El metastore no volvió a crear su esquema.

## 7. Lo que el ETL (Persona B) usa de aquí

- **Para el DDL y la publicación:** la sesión necesita `enableHiveSupport()`. Lo demás (dirección del metastore, ruta
  del warehouse y zona) ya viene de `spark-defaults.conf`.
- **Para el `REFRESH TABLE` en el Thrift Server:**
  `pyhive.hive.connect(host="spark-thrift", port=10000).cursor().execute("REFRESH TABLE medicitas_dw.<tabla>")`.
- **Para E2-12:** `spark.driver.memory` queda fijo en 768 MB en todas las variantes. Si una variante lo cambia, ese
  cambio es parte de la variante.
