# MediCitas

Sistema de citas médicas para varias clínicas a la vez (multi-tenant): cada clínica ve solo sus datos.

- **Etapa 1, plataforma transaccional (OLTP):** tres APIs en FastAPI (`agenda`, `plataforma`, `auditoria`) sobre
  PostgreSQL 16, con Redis como caché, Keycloak para la identidad y nginx como gateway del frontend (React + Vite).
- **Etapa 2, plataforma analítica (OLAP):** Airflow extrae las citas por lotes, Spark las transforma a un warehouse
  Parquet catalogado en Hive Metastore, y Superset muestra cuatro indicadores, cada clínica solo con lo suyo.

Las dos viven en este repositorio y levantan con un solo comando de Docker Compose.

## Contenido

- [Levantar el sistema](#levantar-el-sistema)
- [Estructura del repositorio](#estructura-del-repositorio)
- [Enlaces importantes](#enlaces-importantes)
- [Etapa 1: plataforma transaccional (OLTP)](#etapa-1-plataforma-transaccional-oltp)
- [Etapa 2: plataforma analítica](#etapa-2-plataforma-analítica)
- [Declaración de uso de inteligencia artificial](#declaración-de-uso-de-inteligencia-artificial)

## Levantar el sistema

Requisito: Docker Desktop encendido, con **5 GB de RAM** ([por qué](#requisitos-de-ram-y-lo-que-piden-los-contenedores)).

```bash
cp .env.example .env          # la primera vez; después, cambiar las contraseñas
docker compose up --build -d  # construye y levanta todo; la primera vez tarda unos minutos
docker compose ps             # todo "healthy"; "migraciones" en "Exited (0)"
```

Pruebas: `.\pruebas.ps1` (o `bash pruebas.sh`) corre todas, y `.\pruebas-e2e.ps1` las de punta a punta de la Etapa 2.
Qué hace cada una: [guía de la Etapa 1](docs/guia-etapa1.md#pruebas-automáticas) y
[operación de la Etapa 2](docs/etapa2/16-operacion.md).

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

<details>
<summary>Si algo falla, dónde mirar</summary>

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

</details>

## Enlaces importantes

| Qué | Dónde | Cuenta |
|---|---|---|
| El frontend (demostración con datos en memoria) | http://localhost:8080 | Elegir un usuario en "Probar la demo" |
| Las APIs, referencia interactiva | http://localhost:8080/api/agenda/docs (y `/plataforma`, `/auditoria`) | Token de Keycloak: [usuarios de prueba](docs/guia-etapa1.md#usuarios-de-prueba) |
| Las rutas de las APIs, documentadas | [docs/api.md](docs/api.md) | |
| Consola de Keycloak | http://localhost:8080/auth/admin | `KEYCLOAK_ADMIN*` del `.env` |
| Airflow (el DAG) | http://localhost:8090 | `admin` / `AIRFLOW_ADMIN_PASSWORD` |
| Superset (el dashboard) | http://localhost:8088 | `admin` / `SUPERSET_ADMIN_PASSWORD`; por clínica, `<clínica>-admin` / `SUPERSET_CLINICAS_PASSWORD` |
| Enunciados | [Etapa 1](docs/enunciado.md), [Etapa 2](docs/enunciado-etapa2.md) | |
| Qué prueba cubre cada requisito | [Etapa 1](docs/informe-pruebas.md), [Etapa 2](docs/etapa2/12-matriz-trazabilidad.md) | |

## Etapa 1: plataforma transaccional (OLTP)

### Documentación

| Qué buscas | Dónde está |
|---|---|
| Cómo levantarla, los usuarios de prueba, reservar paso a paso, pruebas y rutas | [docs/guia-etapa1.md](docs/guia-etapa1.md) |
| Arquitectura y decisiones: invariantes en el motor, servicios, gateway, identidad, caché | [docs/arquitectura-etapa1.md](docs/arquitectura-etapa1.md) |
| Diseño de datos: ER, diccionario, 3FN, aislamiento transaccional, índices y caché | [docs/diseno-datos.md](docs/diseno-datos.md) |
| Diseño de seguridad: multi-tenancy, identidad, roles de base de datos y bitácora | [docs/diseno-seguridad.md](docs/diseno-seguridad.md) |
| Documento de diseño completo en PDF | [docs/MediCitas_Documento de diseno.pdf](docs/MediCitas_Documento%20de%20diseno.pdf) |
| Rutas de las APIs: cuerpo, roles y errores | [docs/api.md](docs/api.md) |
| Base de datos: migraciones, semilla, índices y roles | [db/README.md](db/README.md) |
| Servicios: reglas comunes, cómo agregar una ruta y las pruebas | [servicios/README.md](servicios/README.md) |
| Servicio de agenda: reserva, ciclo de vida de la cita y caché | [servicios/agenda/README.md](servicios/agenda/README.md) |
| Informe de pruebas: qué prueba cubre cada requisito e invariante | [docs/informe-pruebas.md](docs/informe-pruebas.md) |

### Diagrama de arquitectura

El navegador habla con un solo punto, `web` (frontend y gateway, puerto 8080), que reenvía `/api/<servicio>/` a cada API y
`/auth/` a Keycloak. Las APIs guardan en PostgreSQL y `agenda` usa Redis como caché.

![Diagrama de arquitectura: navegador, frontend con gateway, las tres APIs, Keycloak, Redis, PostgreSQL y migraciones dentro de la red del compose](docs/Media/Diagrama%20de%20arquitectura.jpg)

<details>
<summary>Diagrama mixto: la misma arquitectura con los módulos de cada servicio por dentro</summary>

![Diagrama mixto: la arquitectura del sistema con los módulos internos de agenda, plataforma, auditoría y común](docs/Media/Diagrama%20Completo.jpg)

</details>

### Recorrido completo de una cita

Con el sistema levantado, un script recorre la vida de una cita contra las APIs reales y muestra cada paso con su
código HTTP:

```powershell
.\recorrido.ps1            # agregar -Pausar para avanzar paso a paso
```

Reserva una cita, comprueba que nadie más puede tomar ese espacio (409), la reprograma, la cancela y registra la
asistencia de una cita pasada. Termina con error si algún paso no responde lo esperado. Detalle de cada paso y cómo
hacerlo a mano con `curl`: [guía de la Etapa 1](docs/guia-etapa1.md#recorrido-completo-de-una-cita-script).

## Etapa 2: plataforma analítica

Todo vive en [`analitica/`](analitica/). El único cambio al OLTP es la migración
[012](db/migrations/012_extraccion_incremental.sql): una versión y una marca de actualización en cada cita, y una cuenta
de solo lectura para extraer, sin acceso a datos de pacientes.

### Documentación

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
| Versiones, puertos, cuentas y todos los comandos (DAG, datos, Spark SQL, pruebas, limpieza) | [16-operacion.md](docs/etapa2/16-operacion.md) |

### Diagrama de arquitectura

```mermaid
flowchart LR
    OLTP[("OLTP<br/>PostgreSQL")]
    CRUDO[("Lotes crudos JSONL<br/>+ manifiesto")]
    DW[("Warehouse Parquet<br/>estrella por mes de atención<br/>catalogado en Hive Metastore")]
    STS["Spark Thrift Server<br/>Spark SQL"]
    SUP["Superset<br/>4 indicadores, roles + RLS"]
    OLTP -- "extracción por lotes<br/>corte + punto de control" --> CRUDO
    CRUDO -- "PySpark<br/>validación, cuarentena, dedup" --> DW
    DW --> STS --> SUP
```

Airflow orquesta la extracción y el ETL con el DAG `medicitas_etl`. Quién habla con quién dentro del entorno:
[09-entorno.md](docs/etapa2/09-entorno.md#1-las-piezas).

### Recorrido completo: de una cita al dashboard

```bash
.\recorrido.ps1                                                             # 1. cambios en el OLTP
docker compose exec airflow-scheduler airflow dags unpause medicitas_etl    # 2. el DAG corre cada hora...
docker compose exec airflow-scheduler airflow dags trigger medicitas_etl    #    ...o ya
```

3. En http://localhost:8088, el dashboard "Indicadores de citas" muestra la carga nueva: la cita cancelada cuenta en la
   tasa de cancelación y "Última carga completada" muestra el lote.

La primera ejecución del DAG hace la carga histórica con todo el OLTP; las siguientes traen solo lo que cambió. La
prueba automática del mismo recorrido es la de CA2 (`.\pruebas-e2e.ps1`). Más comandos:
[16-operacion.md](docs/etapa2/16-operacion.md).

### Requisitos de RAM y lo que piden los contenedores

**Docker necesita 5 GB de RAM.** Con menos, la pila completa más un job de Spark se queda sin memoria y el sistema mata
la JVM ([09](docs/etapa2/09-entorno.md#5-memoria-5-gb-para-docker-medido-el-2026-12-03)). En Windows, en
`%UserProfile%\.wslconfig`, y después `wsl --shutdown` y volver a abrir Docker Desktop:

```ini
[wsl2]
memory=5GB
swap=2GB
```

| Contenedor | Límite | Uso medido en reposo |
|---|---|---|
| `airflow-scheduler` (ahí corren los jobs de Spark del ETL) | 2 GB | 452 MB; **+1,0 a 1,3 GB** mientras corre un job |
| `airflow-webserver` | 1 GB | 608 MB |
| `spark-thrift` | 1 GB | 422 MB |
| `hive-metastore` | 512 MB | 307 MB |
| `superset` | 768 MB | 161 MB |
| `db-analitica` (metadatos de Airflow, Metastore y Superset) | 256 MB | 98 MB |
| `registrar-warehouse`, `superset-init` | 1,5 GB y 768 MB | Corren una vez al levantar y terminan |
| `keycloak` (Etapa 1) | 768 MB | 324 MB |
| Resto de la Etapa 1 (`db`, APIs, `redis`, `web`) | | ~120 MB |

En total, unos **2,6 GB en reposo**. Medido en un Intel Core i5-13420H con 7,7 GB de RAM y Windows 11 (Docker Desktop
sobre WSL 2). Las imágenes de la Etapa 2 ocupan unos 6,2 GB de disco.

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
| `revisar-contenido-documentacion` | Dejar cada `.md` con lo justo, con diagramas donde ahorran lectura | Nosotros elegimos qué cambiar: datos al día, diagramas mermaid, recortes y la forma de este README (una portada que enlaza el detalle). No aprobamos todo lo que propuso |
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
