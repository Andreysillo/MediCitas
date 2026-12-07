# MediCitas

Sistema de gestión de citas para varias clínicas (multi-tenant): cada clínica ve solo lo suyo. Tres APIs en FastAPI
(`agenda`, `plataforma`, `auditoria`) sobre PostgreSQL 16, Redis como caché, Keycloak para la identidad y nginx como
gateway del frontend (React + Vite). Todo levanta con un solo comando de Docker Compose.

La **Etapa 2** agrega una plataforma analítica (OLAP) en el mismo repositorio y el mismo compose. Airflow extrae las
citas por lotes, Spark las transforma a un warehouse Parquet catalogado en Hive Metastore, y Superset muestra cuatro
indicadores, cada clínica solo con lo suyo. Ver [Etapa 2: plataforma analítica](#etapa-2-plataforma-analítica).

## Contenido

- [Documentación](#documentación)
- [Levantar el sistema](#levantar-el-sistema)
- [Probar el sistema](#probar-el-sistema)
- [Etapa 2: plataforma analítica](#etapa-2-plataforma-analítica)
- [Rutas de la API](#rutas-de-la-api)
- [Arquitectura y decisiones de diseño](#arquitectura-y-decisiones-de-diseño)
- [Desarrollo del frontend](#desarrollo-del-frontend)
- [Estructura del repositorio](#estructura-del-repositorio)
- [Declaración de uso de inteligencia artificial](#declaración-de-uso-de-inteligencia-artificial)

## Documentación

| Qué buscas | Dónde está |
|---|---|
| **Rutas de las API documentadas** (cuerpo, roles y errores de cada ruta) | [docs/api.md](docs/api.md) |
| Diseño de datos: ER, diccionario, 3FN, aislamiento transaccional, índices y caché | [docs/diseno-datos.md](docs/diseno-datos.md) |
| Diseño de seguridad: comparación de multi-tenancy, identidad, roles de base de datos y bitácora | [docs/diseno-seguridad.md](docs/diseno-seguridad.md) |
| Documento de diseño completo (las dos partes anteriores) en PDF | [docs/MediCitas_Documento de diseno.pdf](docs/MediCitas_Documento%20de%20diseno.pdf) |
| Base de datos: migraciones, semilla, índices y roles | [db/README.md](db/README.md) |
| Servicios: reglas comunes, cómo agregar una ruta y las pruebas | [servicios/README.md](servicios/README.md) |
| Servicio de agenda: reserva, ciclo de vida de la cita y caché | [servicios/agenda/README.md](servicios/agenda/README.md) |
| **Informe de pruebas**: qué prueba cubre cada requisito funcional y cada invariante, y qué se midió | [docs/informe-pruebas.md](docs/informe-pruebas.md) |
| Enunciado del proyecto | [docs/enunciado.md](docs/enunciado.md) |

## Levantar el sistema

Requisito: Docker Desktop (o Docker con Compose) **encendido**.

```bash
cp .env.example .env          # la primera vez; después, cambiar las contraseñas
docker compose up -d --build  # construye y levanta todo; la primera vez tarda unos minutos
docker compose ps             # todo "healthy"; "migraciones" en "Exited (0)"
```

Cuando termine, el sistema está en **http://localhost:8080**.

Si ya tenías un `.env` de antes, compáralo con `.env.example`: cada variable nueva que falte detiene el compose con un
mensaje `falta X en .env`. Las últimas en agregarse son las de la Etapa 2 (bloque "Etapa 2" del `.env.example`); antes,
`AGENDA_DB_PASSWORD`, `PLATAFORMA_DB_PASSWORD` y `AUDITORIA_DB_PASSWORD` (migración 011). Con una base que ya existía,
`up` aplica solo las migraciones nuevas y conserva los datos.

| Contenedor | Qué hace |
|---|---|
| `db` | PostgreSQL 16. Publicado solo en el equipo local, `127.0.0.1:${PUERTO_BD}` (5423), para pgAdmin o psql |
| `migraciones` | Aplica el esquema y la semilla nuevos, habilita los roles de cada servicio, y termina ([db/](db/README.md)) |
| `keycloak` | Proveedor de identidad (RF17). Importa `keycloak/realm-export.json` al arrancar: nada se configura a mano |
| `redis` | Caché de la disponibilidad (RF7). Sin disco y sin puerto publicado: si se apaga, agenda sigue desde la base |
| `agenda`, `plataforma`, `auditoria` | Las tres APIs ([servicios/](servicios/README.md)). Cada una entra a la base con su propio rol |
| `web` | El frontend compilado y el gateway hacia las APIs y Keycloak, en http://localhost:8080 |

Comandos útiles:

- `docker compose logs -f agenda`: logs en JSON de un servicio.
- `docker compose down`: apaga todo y conserva los datos. `down -v`: también borra la base.
- `docker compose --profile herramientas up -d`: agrega pgAdmin en http://localhost:5050.

## Probar el sistema

**El frontend (http://localhost:8080) es una demostración con datos en memoria: no llama a las APIs.** Sirve para ver
las pantallas y los permisos por rol ("Probar la demo" y elegir un usuario), pero lo que se haga ahí no llega a la base
y se pierde al recargar. Ver [Desarrollo del frontend](#desarrollo-del-frontend).

**El sistema real se prueba contra las APIs**, con un token de Keycloak, igual que lo haría un cliente.

### Usuarios de prueba

Los 18 usuarios son los mismos de la semilla de la base (su `id` en Keycloak es igual al `keycloak_sub` que ya trae
`db/seed/001_catalogos.sql`), todos con la contraseña **`medicitas123`**. Por ejemplo:

| Usuario (Keycloak) | Rol | Clínica |
|---|---|---|
| `plataforma` | ADM_PLATAFORMA | — |
| `san-rafael-admin` | ADM_CLINICA | Clínica San Rafael |
| `san-rafael-recepcion` | RECEPCION | Clínica San Rafael |
| `san-rafael-laura-mendez` | PROFESIONAL | Clínica San Rafael |

(y lo mismo para `del-valle-*` y `los-robles-*`; la lista completa está en
[keycloak/realm-export.json](keycloak/realm-export.json)). Consola de administración de Keycloak:
http://localhost:8080/auth/admin (usuario y contraseña de `KEYCLOAK_ADMIN*` en `.env`; no son credenciales de la aplicación).

### Reservar una cita paso a paso

Los comandos son de bash (en Windows, Git Bash) y necesitan `jq`.

```bash
# 1. Token de un usuario de prueba
TOKEN=$(curl -s http://localhost:8080/auth/realms/medicitas/protocol/openid-connect/token   -d grant_type=password -d client_id=medicitas-api   -d username=san-rafael-recepcion -d password=medicitas123 | jq -r .access_token)

# 2. Catálogo: un servicio y un profesional que lo atienda
curl -s http://localhost:8080/api/plataforma/servicios      -H "Authorization: Bearer $TOKEN"
curl -s http://localhost:8080/api/plataforma/profesionales  -H "Authorization: Bearer $TOKEN"

# 3. Espacios libres (RF7) y reserva (RF9), con un paciente de GET /api/plataforma/pacientes
curl -s "http://localhost:8080/api/agenda/profesionales/<profesional_id>/disponibilidad?servicio_id=<servicio_id>&fecha=2026-11-20"   -H "Authorization: Bearer $TOKEN"
curl -s -X POST http://localhost:8080/api/agenda/citas -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json"   -d '{"paciente_id":"<paciente_id>","profesional_id":"<profesional_id>","servicio_id":"<servicio_id>","inicio":"<un espacio del paso 3>"}'
```

Sin token, cualquier ruta responde 401. Con `san-rafael-recepcion`, `/api/auditoria/bitacora` responde 403: la bitácora es solo
del administrador de la clínica. (`grant_type=password` es cómodo para pruebas; el login real del frontend sería
*authorization code* + PKCE con el *client* `medicitas-web`, que el realm ya trae configurado.)

### Recorrido completo de una cita (script)

Con el sistema levantado, un script hace el recorrido de una cita contra la API real, mostrando cada paso con su código HTTP:

```powershell
.\recorrido.ps1            # PowerShell (Windows)
.\recorrido.ps1 -Pausar    # espera un Enter entre pasos, para explicarlo en vivo
```

Reserva (RF9), el mismo espacio otra vez (409, I1), que el espacio reservado ya no se ofrece (I8), que no se puede dar el
desenlace antes de la hora (422), reprogramar (RF10), cancelar (RF11), cancelar una cancelada (409, RF13) y, sobre una cita
pasada, el desenlace atendida (RF12) y su repetición (409). Termina con error si algún paso no devuelve lo esperado.

Cada corrida deja citas canceladas y consume una cita pasada de la semilla. Esas citas pasadas aún reservadas solo existen
cuando la base tiene unos días: en una base recién creada el último paso se omite con un aviso. `docker compose down -v`
devuelve todo al estado inicial.

### Pruebas automáticas

**Un solo comando corre todas las pruebas** (unitarias y de integración de los tres servicios), contra la misma base real:

```bash
bash pruebas.sh     # Linux, macOS o Git Bash
```

```powershell
.\pruebas.ps1       # PowerShell (Windows)
```

En Windows no uses `bash` desde PowerShell: abre el bash de WSL, que no tiene Docker. Usa `.\pruebas.ps1`, o ejecuta
`pruebas.sh` desde Git Bash. Si PowerShell bloquea el script, corre
`powershell -ExecutionPolicy Bypass -File .\pruebas.ps1`.

No hay que preparar datos: las pruebas arman los suyos. Si un servicio falla, igual se corren los demás y el script termina
con error; si pasan los tres, termina bien (tarda un par de minutos la primera vez, porque construye las imágenes).

Para correr un solo servicio:

```bash
docker compose --profile pruebas run --rm pruebas-agenda        # o pruebas-plataforma, pruebas-auditoria
```

Qué prueba cubre cada requisito funcional e invariante: [docs/informe-pruebas.md](docs/informe-pruebas.md). Cómo se organizan
las pruebas y cuál escribir: [servicios/README.md](servicios/README.md#pruebas).

## Etapa 2: plataforma analítica

```mermaid
flowchart LR
    OLTP[("OLTP<br/>PostgreSQL")]
    CRUDO[("Lotes crudos JSONL<br/>+ manifiesto<br/>/data/crudo")]
    DW[("Warehouse Parquet<br/>estrella por mes de atención<br/>catalogado en Hive Metastore")]
    STS["Spark Thrift Server<br/>Spark SQL"]
    SUP["Superset<br/>4 indicadores, roles + RLS"]
    OLTP -- "extracción por lotes<br/>rol de solo lectura, corte + punto de control" --> CRUDO
    CRUDO -- "PySpark<br/>validación, cuarentena, dedup" --> DW
    DW --> STS --> SUP
```

Airflow orquesta la extracción y el ETL con el DAG `medicitas_etl`.

Todo vive en [`analitica/`](analitica/) y se levanta con el mismo `docker compose up --build -d` de arriba. El único
cambio al OLTP de la Etapa 1 es la migración
[012](db/migrations/012_extraccion_incremental.sql): agrega `version` y `actualizada_en` a `cita`, mantenidas por el
trigger que ya protegía la cita, y el rol `app_extractor` de solo lectura (sin datos de pacientes).

### Documentación de la Etapa 2

**Por dónde empezar:** dos índices que dicen, tema por tema, dónde está cada exigencia del enunciado: [14-etl-warehouse.md](docs/etapa2/14-etl-warehouse.md) (ETL, modelo, particiones, publicación, rendimiento) y [15-extraccion-dag-superset.md](docs/etapa2/15-extraccion-dag-superset.md) (extracción, corte, DAG, Superset y seguridad).

| Qué buscas | Dónde está |
|---|---|
| Formato de los lotes crudos y su manifiesto (contrato 1) | [01-contrato-lote-crudo.md](docs/etapa2/01-contrato-lote-crudo.md) |
| Extracción incremental: ventana, corte consistente, punto de control | [02-estrategia-corte.md](docs/etapa2/02-estrategia-corte.md) |
| Modelo dimensional, diccionario y validaciones (contrato 2) | [03-contrato-warehouse.md](docs/etapa2/03-contrato-warehouse.md) |
| Conjunto de control y resultados esperados, calculados a mano | [04-conjunto-control.md](docs/etapa2/04-conjunto-control.md) |
| Publicación por particiones y recuperación ante fallas | [05-publicacion-recuperacion.md](docs/etapa2/05-publicacion-recuperacion.md) |
| El DAG de Airflow: tareas, parámetros, reintentos | [06-dag.md](docs/etapa2/06-dag.md) |
| Transformación con Spark: validación, cuarentena, versiones, dimensiones y hecho | [07-transformacion.md](docs/etapa2/07-transformacion.md) |
| Conjunto de rendimiento: generador, semilla y tamaño elegido | [08-rendimiento.md](docs/etapa2/08-rendimiento.md) |
| El entorno: Metastore, Thrift Server, versiones y memoria medida | [09-entorno.md](docs/etapa2/09-entorno.md) |
| Superset: dashboard, seguridad por clínica y caché | [10-superset.md](docs/etapa2/10-superset.md) |
| Los cuatro indicadores en Spark SQL: fórmulas, "sin datos" y limitaciones | [11-indicadores.md](docs/etapa2/11-indicadores.md) |
| Qué prueba cubre cada requisito (E2) y criterio de aceptación (CA) | [12-matriz-trazabilidad.md](docs/etapa2/12-matriz-trazabilidad.md) |
| Optimización medida: cuello de botella, dos variantes, resultados y cómo repetirlo | [13-optimizacion.md](docs/etapa2/13-optimizacion.md) |

### Requisitos y recursos medidos

**Docker necesita 5 GB de RAM.** Con menos, la pila completa más un job de Spark se queda sin memoria
([09-entorno.md](docs/etapa2/09-entorno.md#5-memoria-5-gb-para-docker-medido-el-2026-12-03)). En Windows, en
`%UserProfile%\.wslconfig`:

```ini
[wsl2]
memory=5GB
swap=2GB
```

y después `wsl --shutdown` y volver a abrir Docker Desktop.

| Medido en la máquina de desarrollo | |
|---|---|
| Equipo | Intel Core i5-13420H (12 hilos), 7,7 GB de RAM, Windows 11 con Docker Desktop (WSL 2) |
| Memoria en reposo, Etapa 1 + analítica completa | ~2,6 GB |
| Un job de Spark (ETL) | +1,0 a 1,3 GB mientras corre |
| `transformar` sobre el conjunto de rendimiento (348 573 líneas), con toda la pila encendida | 136,5 s |
| Disco de las imágenes de la Etapa 2 | Airflow + Spark 3,2 GB; Hive Metastore 1,6 GB; Superset 1,4 GB |

### Versiones y puertos

| Pieza | Versión | Puerto en el equipo |
|---|---|---|
| Airflow (LocalExecutor), interfaz web | 2.10.5, Python 3.12 | `127.0.0.1:${PUERTO_AIRFLOW}` (8090) |
| Spark (jobs en modo local y Thrift Server) | 3.5.5 (PySpark), Java 17 | ninguno: el Thrift Server solo lo ven Superset y el ETL |
| Hive Metastore | 3.1.3, catálogo en PostgreSQL | ninguno |
| Superset | 4.1.2, con pyhive 0.7.0 | `127.0.0.1:${PUERTO_SUPERSET}` (8088) |
| PostgreSQL de metadatos (`db-analitica`: Airflow, Metastore, Superset) | 16.15 | ninguno |

Los puertos de la Etapa 1 siguen igual: 8080 (web), 8081 (Keycloak) y `127.0.0.1:5423` (base del OLTP).

### Cuentas

| Dónde | Usuario | Contraseña (`.env`) | Qué puede |
|---|---|---|---|
| Airflow, http://localhost:8090 | `admin` | `AIRFLOW_ADMIN_PASSWORD` | Todo: herramienta del evaluador |
| Superset, http://localhost:8088 | `admin` | `SUPERSET_ADMIN_PASSWORD` | Todo: herramienta del evaluador |
| Superset | `san-rafael-admin`, `del-valle-admin`, `los-robles-admin` (y `norte-admin`, `sur-admin`, `andina-admin` del conjunto de control) | `SUPERSET_CLINICAS_PASSWORD` | Solo el dashboard, solo su clínica. Sin SQL Lab ni edición |

### Comandos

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
[02-estrategia-corte.md](docs/etapa2/02-estrategia-corte.md#la-carga-histórica-de-este-repositorio). Cada tarea deja en su log una línea JSON con lo leído,
válido, rechazado y aplicado.

**Ver el punto de control de la extracción:**

```bash
docker compose exec airflow-scheduler cat /data/control/extraccion_checkpoint.json
```

**Generar datos:**
- Conjunto de control (3 lotes escritos a mano, con todos los casos especiales):
  `python analitica/conjunto_control/generar_control.py <carpeta>` ([04](docs/etapa2/04-conjunto-control.md)).
- Conjunto de rendimiento (volumen y semilla ajustables), en `/data/rendimiento`, aparte de los datos reales
  ([08](docs/etapa2/08-rendimiento.md)):

```bash
docker compose exec airflow-scheduler python /opt/analitica/rendimiento/generar_rendimiento.py --citas 300000 --semilla 2026
```

**Consultar el warehouse en Spark SQL**, sin Superset:

```bash
# Registrar las tablas en Hive Metastore (cada publicación ya lo hace; sirve antes de la primera carga):
docker compose exec airflow-scheduler python -m etl registrar
docker compose exec spark-thrift beeline -u jdbc:hive2://localhost:10000 -e "SHOW TABLES IN medicitas_dw"
# Un indicador, por clínica y periodo (los cuatro y sus variables: docs/etapa2/11-indicadores.md):
docker compose exec spark-thrift beeline -u jdbc:hive2://localhost:10000 --silent=true --hivevar clinica=todas --hivevar desde=2026-11 --hivevar hasta=2026-12 --hivevar desglose=total -f /opt/analitica/spark/consultas/b_ausentismo.sql
```

**Comprobar que las piezas se hablan.** Spark registra una tabla en el Metastore y el Thrift Server la consulta:

```bash
docker compose exec airflow-scheduler python /opt/analitica/spark/humo_entorno.py
```

**Repetir el experimento de optimización (E2-12)**, en un contenedor aparte, con la pila apagada para no meter ruido
(~30 min con 5 repeticiones). Deja cada corrida en `docs/etapa2/experimento/resultados.json`
([13](docs/etapa2/13-optimizacion.md)):

```bash
docker compose run --rm --entrypoint python -v ./docs/etapa2/experimento:/resultados pruebas-rendimiento /opt/analitica/experimento/medir.py --repeticiones 5 --salida /resultados
```

**Pruebas.** `.\pruebas.ps1` (o `bash pruebas.sh`) también corre las de la Etapa 2: extractor, DAG, ETL y generador.
Cada grupo por separado: `docker compose --profile pruebas run --rm pruebas-extraccion` (o `pruebas-dags`,
`pruebas-etl`, `pruebas-rendimiento`).

**Pruebas de punta a punta** (aplican los lotes de control con el DAG real y revisan el warehouse y Superset):

```powershell
.\pruebas-e2e.ps1              # o: bash pruebas-e2e.sh
.\pruebas-e2e.ps1 -Conservar   # deja la pila de pruebas encendida para mirarla (Superset en http://localhost:18088)
```

Corren en una **pila desechable**: otro proyecto de compose (`medicitas-pruebas`) con volúmenes propios y el warehouse
vacío, que se borra al terminar.
- El script detiene la pila principal mientras tanto, porque no caben dos en 5 GB, y la vuelve a encender al final.
  Sus datos no se tocan.
- Las pruebas se niegan a correr fuera de esa pila, porque modifican el warehouse.
- En la pila de pruebas el DAG no tiene programación: solo corren las ejecuciones que lanza cada prueba.
- Cubren CA1 a CA7 ([analitica/e2e/](analitica/e2e/)). Qué hace cada archivo y qué verifica está en la
  [matriz requisito–prueba–evidencia](docs/etapa2/12-matriz-trazabilidad.md#2-criterios-de-aceptación).
- La prueba de CA1 reinicia servicios entre dos fases, así que solo corre con la suite completa (sin argumentos para
  pytest). La del desenlace de CA2 se salta si se corre antes de que abran las clínicas (7:00 en Costa Rica).
- Todo tarda unos 25 minutos.

**Limpiar:**
- `docker compose down` apaga todo y **conserva** los datos.
- `docker compose down -v` borra **todos** los volúmenes: la base del OLTP, los lotes crudos y el punto de control, el
  warehouse, el catálogo del Metastore y los metadatos de Airflow y Superset. Al volver a levantar, Superset y sus
  cuentas se recrean solos, y la siguiente ejecución del DAG vuelve a hacer la carga inicial.

### Qué persiste

| Volumen | Qué guarda |
|---|---|
| `datos_postgres` | El OLTP |
| `datos_analitica` (montado en `/data` en todos los contenedores de la analítica) | Lotes crudos y manifiestos, punto de control, warehouse Parquet |
| `datos_analitica_meta` | `db-analitica`: metadatos de Airflow, catálogo del Hive Metastore y metadatos de Superset |
| `airflow_logs` | Los logs de cada tarea del DAG |

## Rutas de la API

**Rutas de las API documentadas: [docs/api.md](docs/api.md)**, con cada ruta, su cuerpo, sus roles y sus errores.
La referencia interactiva, generada desde el código, está en cada servicio:

| Servicio | Prefijo (por el gateway) | Referencia interactiva | Qué cubre |
|---|---|---|---|
| Agenda | `/api/agenda` | http://localhost:8080/api/agenda/docs | Horarios, bloqueos, disponibilidad y citas (RF5 a RF13, RF20) |
| Plataforma | `/api/plataforma` | http://localhost:8080/api/plataforma/docs | Clínicas, usuarios, catálogo, pacientes y notas (RF1 a RF4, RF14 a RF16) |
| Auditoría | `/api/auditoria` | http://localhost:8080/api/auditoria/docs | Bitácora y reportes (RF19, RF21) |

## Arquitectura y decisiones de diseño

El razonamiento completo, con alternativas y trade-offs, está en [docs/diseno-datos.md](docs/diseno-datos.md) y
[docs/diseno-seguridad.md](docs/diseno-seguridad.md). Aquí, lo esencial.

### Vista general

El navegador habla con un solo punto, el contenedor `web` (frontend y gateway nginx, puerto 8080). Desde ahí, `/api/<servicio>/`
llega a la API que corresponde y `/auth/` a Keycloak. Las tres APIs validan los tokens contra las llaves públicas de Keycloak
(`plataforma` además lo usa para crear cuentas), `agenda` guarda copias de la disponibilidad en Redis, y las tres consultan
PostgreSQL con SQL parametrizado. El servicio `migraciones` prepara el esquema y la semilla antes de que arranque nada más.

![Diagrama de arquitectura: navegador, frontend con gateway, las tres APIs, Keycloak, Redis, PostgreSQL y migraciones dentro de la red del compose](docs/Media/Diagrama%20de%20arquitectura.jpg)

<details>
<summary>Diagrama mixto: la misma arquitectura con los módulos de cada servicio por dentro</summary>

![Diagrama mixto: la arquitectura del sistema con los módulos internos de agenda, plataforma, auditoría y común](docs/Media/Diagrama%20Completo.jpg)

</details>

### Las citas no se solapan: lo garantiza el motor (I1 e I2)

Un `if` en el código no basta: si dos recepcionistas reservan el mismo espacio a la vez, ambas consultas ven
el espacio libre y las dos insertan. Por eso la regla vive en PostgreSQL, en
[db/migrations/004_citas.sql](db/migrations/004_citas.sql):

```sql
EXCLUDE USING gist (profesional_id WITH =, tstzrange(inicio, fin, '[)') WITH &&)
  WHERE (estado IN ('RESERVADA','ATENDIDA','AUSENTE'))
```

Se lee: "no puede haber dos citas del mismo profesional con rangos de tiempo que se traslapan, mirando solo
las que ocupan espacio".

- `'[)'` incluye el inicio y excluye el fin, así que 9:00–9:30 y 9:30–10:00 pueden convivir.
- El `WHERE` hace que cancelar o reprogramar libere el espacio sin borrar la cita (I7).
- Hay una exclusión gemela para el paciente (I2).
- Con concurrencia, la segunda transacción espera a la primera y, si chocan, falla con `23P01`; la API lo
  traduce a **409**.

### Una clínica nunca se mezcla con otra: claves foráneas compuestas (I5)

Cada tabla lleva `clinica_id`. Las claves foráneas incluyen la clínica: `cita (clinica_id, profesional_id)`
apunta a `profesional (clinica_id, id)`.

Con una clave simple, el motor solo comprobaría que el profesional exista, y una cita de la clínica A podría
quedar atada a un profesional de la B. Con la compuesta, el profesional debe ser de la **misma** clínica de la
cita; si no, el motor rechaza (`23503`, que la API traduce a 422).

Esto garantiza que **los datos son coherentes**, no **quién** puede verlos. De eso se encarga la sesión
(el token de Keycloak dice quién es el usuario, y su clínica sale de la tabla `usuario`) y el código que filtra por ella. Son dos capas: si el código se
equivoca, las claves compuestas impiden que los datos se mezclen.

### Migraciones: el mismo esquema en todos lados

[db/aplicar.sh](db/aplicar.sh) aplica los archivos de `db/migrations/` y `db/seed/` en orden, cada uno una
sola vez (lo anota en `schema_migrations`), completo o nada, y se detiene si algo falla. Lo corre el servicio
`migraciones` del compose antes de las APIs: así la base de cualquier entorno (la tuya, la del equipo, la del
servidor) llega al mismo esquema, y ninguna API arranca sobre uno incompleto. Un cambio nuevo es siempre la
migración siguiente; nunca se edita una ya aplicada.

### Servicios separados, no un monolito

`agenda`, `plataforma` y `auditoria` son contenedores distintos. Si uno cae, los demás siguen: sin `agenda`
no se puede reservar, pero sí gestionar pacientes o consultar la bitácora. El punto compartido es la base de
datos: si cae, las tres responden 503 hasta que vuelve. Además, cada persona edita su propia carpeta sin
pisar a la otra. Los servicios no se llaman entre sí, y cada tabla la escribe un solo servicio
([servicios/](servicios/README.md)).

Lo que comparten vive en `comun/`: el arranque de la app (pool de conexiones, errores, logs), la sesión (validación del token) y
las transacciones. Cada servicio se divide en un módulo por requisito.

![Diagrama de módulos por servicio: auditoría, plataforma, agenda y el paquete común, con las funciones de cada módulo](docs/Media/Diagrama%20de%20modulos.png)

### nginx: servidor del frontend y gateway

El contenedor `web` hace dos cosas: sirve los archivos del frontend y reenvía `/api/<servicio>/` al
contenedor que corresponde, así el navegador habla con un solo origen.

Por defecto nginx resuelve los nombres de sus destinos al arrancar y **se niega a iniciar** si alguno no
responde. Aquí el destino va en una variable ([frontend/nginx.conf](frontend/nginx.conf)), y se resuelve en
cada solicitud: la página arranca aunque una API esté caída, esa API responde 502 y las demás siguen. Cuando
vuelve, funciona sin reiniciar nada.

### Identidad: Keycloak, no código propio

Las APIs no implementan login: lo hace Keycloak, que corre como un contenedor más. Su realm (`medicitas`), roles,
*clients* y usuarios de prueba se importan de [keycloak/realm-export.json](keycloak/realm-export.json) al arrancar. Cada
API valida el token contra las llaves del realm y busca al usuario en la base, de donde salen su clínica y su rol. Por qué
así (y por qué no se valida `aud`): [docs/diseno-seguridad.md](docs/diseno-seguridad.md#2-identidad-delegada-keycloak).

### Caché de disponibilidad (Redis)

RF7 (qué horas libres tiene un profesional) es la consulta que más veces se ejecuta, y calcularla en PostgreSQL cuesta.
Por eso se sirve desde Redis, que corre en el Compose sin disco y sin puerto publicado. **Redis solo guarda copias**: la verdad
siempre está en PostgreSQL, y si Redis se apaga, la agenda sigue funcionando desde la base, algo más lenta.

#### Cómo pensarla: una pizarra con hojas

Imagina la recepción de la clínica:

- **La agenda oficial es PostgreSQL.** Siempre es correcta, pero contestar "¿qué horas libres tiene la Dra. Méndez el lunes?"
  obliga a revisar horarios, bloqueos y citas.
- **Redis es una pizarra con hojas ya resueltas**, por ejemplo: «Dra. Méndez · lunes 16 · Control de 15 min → libres 8:00, 8:15,
  8:30…». Leer una hoja es casi instantáneo.
- **Cada hoja es la copia de UNA consulta**. Su título es la *clave*: clínica, profesional, servicio, duración, fecha y un número
  de edición. Si cualquiera de esos datos cambia, el título es otro y se busca (o se crea) otra hoja.
- **Cada profesional tiene un letrero con su número de edición.** Reservar, cancelar, reprogramar o cambiar sus horarios o
  bloqueos sube el letrero (de 7 a 8). Las hojas de la edición 7 siguen en la pizarra, pero nadie las vuelve a buscar: todos
  piden la 8. Así, **un solo número invalida todas las fechas y servicios de ese profesional**, sin buscar hoja por hoja.
- **Un conserje tira cada hoja a los 5 minutos** (el *TTL*). No repone nada ni vuelve a una versión anterior: solo la tira, y la
  siguiente consulta la recalcula. Es una red de seguridad por si un letrero no llegó a subir; no es lo que mantiene correcta
  la caché.

Un ejemplo, con Ana y Beto que consultan, y Luis que reserva:

| Hora | Qué ocurre | Letrero | Hojas en la pizarra |
|---|---|---|---|
| 9:00 | Ana consulta el lunes 16. No hay hoja: se calcula en PostgreSQL y se cuelga la hoja | 7 | edición 7 |
| 9:01 | Beto consulta lo mismo: lee la hoja, sin calcular | 7 | edición 7 |
| 9:02 | Luis reserva las 8:00. Primero la cita queda **confirmada** en PostgreSQL; luego sube el letrero; recién entonces se le responde | 8 | edición 7 (invisible) |
| 9:03 | Ana vuelve a consultar: busca la edición 8, no hay hoja, calcula, ya no ve las 8:00 libres y cuelga la hoja nueva | 8 | edición 7, edición 8 |
| 9:05 | El conserje tira la hoja de la edición 7 | 8 | edición 8 |

Por eso la caché **no miente** (invariante I8): quien reserva nunca ve su espacio libre al volver a consultar, y no hay que
esperar a que venza nada. El orden importa: si el letrero subiera *antes* de confirmar la cita, alguien podría colgar una hoja
nueva sin ver todavía la reserva, y esa hoja falsa se quedaría.

Tres cosas que suelen confundirse:

1. **Cambiar la duración de un servicio no sube el letrero.** La duración está en el título de la hoja, así que las consultas
   piden hojas nuevas por su cuenta. Por eso `plataforma` puede editar servicios sin saber que existe Redis.
2. **Si la pizarra se llena,** Redis tira hojas primero y nunca letreros: si un letrero desapareciera, volvería a 0 y podrían
   reaparecer hojas viejas.
3. **Redis no guarda nada en disco, a propósito.** Al reiniciarse arranca con la pizarra vacía, y eso siempre es correcto. Un
   respaldo traería hojas que quizá ya no son verdad.

Con los índices de la base, una hoja ahorra unos 2 ms por consulta; sin ellos, más del doble
([medición](servicios/agenda/README.md#qué-se-midió-t34)). Todas las decisiones, la incoherencia que queda y por qué:
[servicios/agenda/README.md](servicios/agenda/README.md#caché-de-disponibilidad-rf7-i8).

## Desarrollo del frontend

> El frontend todavía usa datos de prueba en memoria; cada función de `frontend/src/api/` se cambiará por un
> `fetch` a `/api/<servicio>/...`.

Requisito: Node.js 22 o superior.

```bash
cd frontend
npm install      # solo la primera vez o cuando cambie package.json
npm run dev      # abre http://localhost:5173
```

- La raíz (`#/`) es la landing promocional (producto ficticio). El logo de la barra lateral regresa a ella.
- **"Probar la demo"** abre el ingreso: se elige rol, clínica y usuario de prueba. Dentro solo aparece lo que ese rol puede ver, como pasará luego con el token de Keycloak. **"Cambiar de rol"** vuelve a esa pantalla y **"Salir"** regresa a la landing.
- Los cambios hechos en la página viven en memoria: al recargar vuelven los datos de prueba.
- `npm run build` verifica los tipos y compila. Conviene correrlo antes de hacer commit.

## Estructura del repositorio

```
compose.yml    levanta todo el sistema; .env.example trae las variables que necesita
frontend/      React + Vite; en Docker lo sirve nginx (nginx.conf)
servicios/     las tres APIs (FastAPI), su infraestructura común y las pruebas compartidas
db/            migraciones, semilla y pruebas del esquema
keycloak/      configuración del realm (identidad y roles), importada al arrancar
analitica/     Etapa 2: extraccion/, etl/ (Spark), dags/ (Airflow), superset/, metastore/, spark/, rendimiento/, db/,
               conjunto_control/ (generador del conjunto de control), e2e/ (pruebas de punta a punta)
docs/          enunciado, referencia de la API y documentos de diseño (docs/etapa2/: la Etapa 2)
```

**Si algo falla, dónde mirar:**

| Si falla... | Mirar |
|---|---|
| `docker compose up` se detiene con `falta X en .env` | `.env.example`: copiar la variable que falta |
| Las migraciones o la semilla | `db/migrations/`, `db/seed/` y `db/aplicar.sh` ([db/](db/README.md)) |
| Una API responde 401 o 403 sin motivo | `servicios/comun/medicitas_comun/sesion.py` (token), `keycloak/realm-export.json` y el `permisos.py` del servicio |
| Una reserva, la disponibilidad o la caché de horarios | `servicios/agenda/app/` |
| El DAG no aparece o una tarea queda en rojo | `analitica/dags/` y el log de la tarea en Airflow (http://localhost:8090) |
| Un lote crudo o el punto de control | `analitica/extraccion/extraccion.py` y `/data/control/extraccion_checkpoint.json` |
| Una cita en cuarentena o un hecho mal calculado | `analitica/etl/etl/` (`calidad.py`, `versiones.py`, `hecho.py`) y la tabla `etl_cuarentena` |
| El dashboard dice "En actualizacion" y no vuelve | Una publicación a medias: `/data/control/publicacion_en_curso.json`; la arregla `python -m etl recuperar` ([05](docs/etapa2/05-publicacion-recuperacion.md)) |
| Spark SQL no encuentra una tabla | `analitica/spark/ddl/` y `python -m etl registrar` |
| Un indicador da otra cifra | `analitica/spark/consultas/` y el dataset en `analitica/superset/exportacion/datasets/` |
| Una cuenta de clínica ve algo que no debe | `analitica/superset/seguridad.py` (roles y RLS) |
| El dashboard muestra datos viejos | `analitica/dags/cache_superset.py` y `analitica/superset/superset_config.py` |
| El sistema mata la JVM de Spark | Memoria de Docker: 5 GB ([09](docs/etapa2/09-entorno.md#5-memoria-5-gb-para-docker-medido-el-2026-12-03)) |

## Declaración de uso de inteligencia artificial

Durante el desarrollo usamos **Claude Code** (de Anthropic, dentro de VS Code), con modelos de la familia Claude Opus y
Sonnet. Lo declaramos aquí, como pide el enunciado, y describimos qué hizo la herramienta y qué decidió y comprobó el grupo.

### Cómo se usó

| Uso | Qué hizo la herramienta | Qué hizo el grupo |
|---|---|---|
| **Preguntas de diseño antes de programar** | Antes de escribir cada pieza importante planteó la decisión como pregunta, con alternativas y su costo: por ejemplo, si un invariante debía vivir en el motor o en la aplicación, o cuánto aislamiento pedirle a la transacción de reserva | Eligió entre las alternativas y fijó el alcance (por ejemplo, dejar el frontend como demostración con datos en memoria y no conectarlo a las APIs en esta etapa) |
| **Repasar y explicar temas técnicos de forma simple** | Explicó conceptos con analogías y ejemplos concretos (la pizarra de la caché, dos recepcionistas sobre el mismo espacio, el orden de los bloqueos y el deadlock) y ayudó a repasar para la defensa | Pidió esas explicaciones para poder defender cada decisión por su cuenta; varias quedaron en esta documentación |
| **Código, pruebas y documentación** | Escribió borradores de código (reserva transaccional, disponibilidad, caché con Redis, triggers y migraciones), de las pruebas (unitarias, concurrencia, barrido de aislamiento, matriz de permisos) y de la documentación, incluido el documento de diseño de datos | Revisó, ejecutó y corrigió lo producido, y confirmó cada cambio con un commit propio |
| **Frontend** | Ayudó a construirlo (landing, ingreso por rol y pantallas con sus permisos) a partir de lo que se le pidió, y a pulirlo | Aportó las inspiraciones y las ideas, y definió cómo debía ser el frontend; revisó el resultado y pidió los ajustes |
| **Verificación** | Corrió las pruebas contra la base real, midió los índices y la caché, y comprobó que las pruebas fallan cuando se rompe a propósito la regla que cubren | Decidió qué se midió y qué cuenta como correcto; contrastó lo que dijo la herramienta con el comportamiento observado (por ejemplo, una afirmación suya sobre qué responde la API cuando cae la base se corrigió contra lo medido) |

### Lo que la herramienta no hizo

- **No hizo commits.** Todos los commits del repositorio los hicieron las personas del grupo, desde su cuenta.
- **No decidió por el grupo.** Las decisiones de diseño, el alcance y las compensaciones aceptadas (lo que se sacrificó en cada una está escrito en los documentos de diseño) las tomó el grupo.
- **No sustituye la defensa.** Cada integrante responde de forma individual por lo que está en este repositorio.

### Etapa 2

Usamos la misma herramienta, Claude Code, con modelos Claude Opus y Sonnet. Lo de arriba sigue valiendo: la
herramienta no hizo commits ni tomó decisiones de diseño. Para la Etapa 2 se agrega lo siguiente.

**Instrucciones compartidas: [CLAUDE.md](CLAUDE.md).** El profesor recomendó usar la IA de forma eficiente, así que
el repositorio trae un archivo que el asistente de cada integrante lee al empezar. Resume qué se construye, los
invariantes que no se negocian, las convenciones, cómo se prueba y las trampas ya encontradas. También indica qué
documento de `docs/etapa2/` corresponde a cada pieza, para que el asistente lea solo ese y no todo el diseño. Así los
dos asistentes trabajan con las mismas reglas, y un cambio de contrato se hace primero en el documento.

**Skills del proyecto: [.claude/skills/](.claude/skills/).** Son procedimientos escritos que el asistente sigue
cuando se le pide una tarea repetible. Las que mueven o borran archivos primero proponen y esperan nuestra aprobación.

| Skill | Para qué | Cómo se controla |
|---|---|---|
| `seguir-enunciado` | Responder qué exige el enunciado sin suponer | Lee primero `reglas.md`, una memoria de reglas con la cita del enunciado. Si una regla falta, la busca en el enunciado y la agrega con su cita |
| `codigo-legible` | Partir en varias líneas el código apretado | Usa formateadores (black y prettier). `verificar.py` comprueba que cada `.py` tenga el mismo árbol sintáctico y los mismos comentarios que antes, y después se corren las pruebas |
| `ordenar-documentacion` | Decidir qué `.md` se quedan, se combinan o se borran | Propone primero y aplica solo lo aprobado, sin romper enlaces. Así se combinó el borrador del modelo lógico con el diseño de datos |
| `revisar-contenido-documentacion` | Dejar cada `.md` con lo justo, con diagramas donde ahorran lectura | Nosotros elegimos qué cambiar: datos al día, diagramas mermaid y recortes. No aprobamos todo lo que propuso |
| `revisar-estructura-repo` | Que alguien ajeno al proyecto encuentre rápido dónde vive cada cosa | Propone cada movimiento con su costo. Por ejemplo, el generador del conjunto de control pasó a `analitica/` y se agregó la tabla "Si algo falla, dónde mirar" en [Estructura del repositorio](#estructura-del-repositorio) |

| Uso | Qué hizo la herramienta | Qué hizo el grupo |
|---|---|---|
| **Diseño y contratos** | Redactó borradores de los documentos de `docs/etapa2/`, incluidos los contratos entre los dos integrantes (lote crudo, warehouse, interfaz del DAG). Presentó cada decisión con alternativas y su costo | Eligió entre las alternativas y fijó los contratos. Por ejemplo: una clínica desconocida va a cuarentena; cada ejecución aplica todos los lotes pendientes; las pruebas de punta a punta corren en una pila desechable |
| **Código** | Escribió borradores del extractor, del DAG, de la configuración del entorno (Metastore, Thrift Server, Superset), de la seguridad de Superset y del generador de rendimiento | Revisó, ejecutó y corrigió lo producido, y confirmó cada cambio con un commit propio |
| **Pruebas** | Escribió borradores de las pruebas y las corrió contra la pila real, incluidas las de punta a punta | Fijó los resultados esperados **a mano**, en el [conjunto de control](docs/etapa2/04-conjunto-control.md), antes de tener el código. Las pruebas comparan contra esas tablas, no contra lo que calcula el propio programa |
| **Diagnóstico** | Investigó las fallas que aparecieron al integrar. Por ejemplo, la barra de progreso de Spark se pegaba al JSON que lee Airflow, y cada sesión del Thrift Server leía la lista de archivos de una publicación anterior | Confirmó cada causa con una reproducción antes de aceptar el arreglo. Las que pueden repetirse quedaron anotadas en `CLAUDE.md` |

**Qué verificamos nosotros.**
- Los indicadores coinciden con las tablas calculadas a mano, por Spark SQL y por Superset, tras cada lote
  ([matriz](docs/etapa2/12-matriz-trazabilidad.md)).
- La pila se levanta desde cero con un solo comando.
- La carga histórica real concilia: 1998 citas en el OLTP y 1998 en el warehouse.
- Cada cuenta de clínica ve solo lo suyo.
