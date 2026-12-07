# MediCitas — Etapa 2 (plataforma analítica OLAP)

Instrucciones para el asistente de IA de los dos integrantes. Curso: Arquitectura e Ingeniería de Datos. Grupo de 2 (Persona A y Persona B). Entrega: sábado 6 de diciembre de 2026, 22:00
Responde y documenta siempre en español.

**Uso eficiente del contexto:** no leas todo `docs/olap/` de entrada. Lee solo el documento de la pieza que vas a tocar
(tabla de abajo) y el código que esa pieza usa. Si algo no cuadra con un documento, se cambia el documento primero y se
avisa al otro integrante.

## Qué se construye

OLTP PostgreSQL (Etapa 1) → Airflow → extracción a lotes crudos (JSONL) → PySpark (ETL) → Parquet catalogado en Hive
Metastore → Spark Thrift Server (Spark SQL) → Apache Superset (4 indicadores, roles + RLS).
Todo levanta con un único `docker compose up --build -d` desde un `.env` preparado desde `.env.example` (E2-11). Spark en
modo local, sin clúster. Sin Kafka, Neo4j ni outbox.

## Fuente de verdad: `docs/olap/`

| Doc | Tema | Código |
|---|---|---|
| 01 | Contrato del lote crudo (JSONL, manifiesto, escritura atómica) | `analitica/extraccion/` (A) |
| 02 | Corte consistente, ventana por `actualizada_en`, checkpoint, rol `app_extractor` | `analitica/extraccion/`, `db/migrations/012*` |
| 03 | Contrato del warehouse `medicitas_dw` (DDL, claves, miembro inferido, validaciones) | `analitica/spark/ddl/`, `analitica/etl/` (B) |
| 04 | Conjunto de control y resultados esperados (verificados a mano) | `analitica/conjunto_control/generar_control.py` |
| 05 | Publicación por staging, diario, bloqueo, recuperación | `analitica/etl/etl/publicacion.py` (B) |
| 06 | DAG e interfaz `python -m etl <fase>` (contrato A ↔ B) | `analitica/dags/` (A) |
| 07 | Transformación: validación, cuarentena, deduplicación | `analitica/etl/` (B) |
| 08 | Conjunto de rendimiento | `analitica/rendimiento/` (A) |
| 09 | Entorno: versiones, memoria medida, seguridad | `compose.yml`, `analitica/{airflow,metastore,spark}/` |
| 10 | Superset: dashboard, roles, RLS, caché | `analitica/superset/` (A) |
| 11 | Indicadores en Spark SQL | `analitica/spark/consultas/` (B) |
| 12 | Matriz requisito–prueba–evidencia (actualizarla al agregar una prueba) | todas las pruebas |
| 13 | Optimización medida (E2-12): una sola lectura del archivo de citas | `analitica/experimento/`, `analitica/etl/etl/calidad.py` (B) |
| 14 | Índice para el evaluador: ETL, modelo, particiones, publicación, rendimiento | (B) |
| 15 | Índice para el evaluador: extracción, corte, DAG, Superset y seguridad | (A) |
| 16 | Operación: versiones, puertos, cuentas y comandos (DAG, datos, Spark SQL, pruebas, limpieza) | (ambos) |

Etapa 1 (OLTP) está en este mismo repositorio; su esquema son las migraciones de `db/migrations/`. El README tiene
versiones, puertos, cuentas y comandos.

Lo que exige el curso está en `docs/olap/enunciado.md`. Ante una duda sobre qué es obligatorio, usar la skill
`seguir-enunciado` (memoria de reglas con cita) en vez de suponer.

## Skills del proyecto (`.claude/skills/`)

| Skill | Para qué |
|---|---|
| `seguir-enunciado` | Responder qué exige el enunciado leyendo su memoria de reglas, sin suponer |
| `codigo-legible` | Partir líneas apretadas sin cambiar el comportamiento ni los comentarios (`verificar.py` lo comprueba) |
| `ordenar-documentacion` | Decidir qué .md se quedan, se combinan o se borran, sin romper enlaces |
| `revisar-contenido-documentacion` | Dejar cada .md con lo justo, con diagramas donde ahorran lectura |
| `revisar-estructura-repo` | Mapa "si falla X, mirar Y" y propuestas de carpetas con su costo |

Las que mueven o borran archivos proponen primero y esperan aprobación.

## Invariantes que no se negocian

- Hecho `fact_cita`: snapshot acumulativo, una fila por `(clinica_id, cita_id)`. Estado como columna degenerada más banderas
  0/1. No hay `dim_paciente` ni datos personales o clínicos en la capa analítica (E2-10).
- `dim_fecha` con 3 roles: creación, atención programada, cierre.
- Dimensiones SCD tipo 1: se reconstruyen completas en cada carga pero **conservan sus claves sustitutas**. La fila `-1` es
  "No aplica".
- Clave de dimensión desconocida → **miembro inferido** (`es_inferido = true`); nunca se descarta el hecho. Excepción: una
  clínica desconocida va a cuarentena (sin su zona horaria no hay partición).
- Partición `anio_mes_atencion` (`yyyy-MM`) en la **hora local de la clínica**. Los timestamps se guardan y procesan en UTC.
- Idempotencia: repetir un lote no cambia nada. Deduplicar por `(cita_id, version)`; una versión atrasada nunca revierte un
  estado más nuevo. Inválidos a `etl_cuarentena` con motivo, sin detener el lote.
- Extracción: cota inferior **inclusiva** en `actualizada_en`, `clock_timestamp()`, corte con `LOCK TABLE cita IN SHARE
  MODE` dentro de `extraccion_tomar_corte()`. El checkpoint avanza solo después de persistir y validar el lote.
- Publicación: staging → validación → bloqueo (`etl_ultima_carga.estado_capa`) → intercambio con respaldo → particiones →
  `REFRESH TABLE` → caché de Superset. Ante falla se **revierte**. `recuperar` es la primera tarea del DAG.
- Los datasets de Superset son virtuales y devuelven 0 filas si la capa no está `DISPONIBLE`.
- Indicadores (definiciones exactas en 04): denominador cero = "sin datos" (`NULL`), no 0.
- El OLTP solo cambia con la migración 012. No tocar nada más de Etapa 1.

## Convenciones

- Todas las rutas salen de `DATA_ROOT` (`/data`): `crudo/`, `warehouse/`, `control/`. Volumen compartido `datos_analitica`.
- Fallas inyectadas solo para pruebas (CA4): `FALLAR_TRAS_ENTRADA=<n>` (publicación), `FALLAR_EXTRACCION_EN=archivos|renombrado`.
- Secretos únicamente por `.env` (fuera del repo); `.env.example` sí se versiona. No entregar `.venv`, volúmenes ni credenciales.
- **La IA no hace commits.** Propone el mensaje y la lista de archivos para `git add`; el integrante commitea (se evalúa
  el aporte individual). Formato: `feat:`, `fix:`, `docs:`, `test:`, `refactor:` + descripción en español. Un tema por commit.

## Cómo se prueba

- Todo: `.\scripts\pruebas.ps1` o `bash scripts/pruebas.sh`. Un grupo: `docker compose --profile pruebas run --rm pruebas-etl` (o
  `pruebas-dags`, `pruebas-extraccion`, `pruebas-rendimiento`). Las del ETL tardan ~15 min.
- Punta a punta (CA3, CA5, CA6…): `.\scripts\olap\pruebas-e2e.ps1` o `bash scripts/olap/pruebas-e2e.sh`. Levanta una pila **desechable**
  (`medicitas-pruebas`, warehouse vacío), corre `analitica/e2e/` y la borra; la pila principal se detiene mientras tanto.
  Ayudantes en `analitica/e2e/conftest.py`: `airflow.ejecutar({...})`, `spark_sql(...)`, `superset("norte-admin")`.
- Se compara contra las tablas de 04 (lotes `L20261125T000000Z`, `L20261220T000000Z`, `L20261222T000000Z`), no contra
  otro programa.

## Trampas ya encontradas (no repetirlas)

- `DROP DATABASE medicitas_dw CASCADE` en el metastore **borra los Parquet** de la carpeta de la base.
- Airflow junta stderr con stdout y guarda la última línea: nada puede escribir sin salto de línea (por eso
  `spark.ui.showConsoleProgress false`). El JSON de resultado va en una sola línea.
- Cada sesión del Thrift Server recuerda la lista de archivos de las tablas que leyó: después de publicar, consultar con una
  conexión nueva (Superset ya lo hace).
- En Git Bash, las rutas `/opt/...` pasadas a `docker` se convierten a rutas de Windows: usar `MSYS_NO_PATHCONV=1`.
- Memoria: la pila completa necesita ~5 GB para WSL (`.wslconfig`, ver 09). Con menos, el sistema mata la JVM de Spark.
- Al partir el DDL en sentencias, no cortar por un `;` que esté dentro de un `COMMENT`.

## Reparto

- **A:** migración 012 y extractor, DAG, entorno Docker, Superset (datasets, gráficos, dashboard, roles, RLS, caché),
  generador de rendimiento, pruebas CA3, CA5, CA6.
- **B:** ETL PySpark, dimensiones y miembros inferidos, particiones, publicación y recuperación, DDL de Hive, consultas
  Spark SQL, experimento de optimización (E2-12), pruebas CA2, CA4, CA7.
- **Ambos:** carga histórica, CA1, CA8, matriz requisito–prueba–evidencia, README, video, declaración de uso de IA.
