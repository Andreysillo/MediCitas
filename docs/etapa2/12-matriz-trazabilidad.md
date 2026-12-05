# Matriz requisito–prueba–evidencia

Este documento junta en un solo lugar qué prueba cubre cada requisito, sea un criterio de aceptación (CA) o un
requisito técnico (E2). Cada prueba lo dice también en su propio docstring, por ejemplo
`"""CA5, E2-5. Q01 a Q03 del lote 2..."""`. Si se agrega una prueba, se agrega aquí.

**De dónde sale el resultado esperado.** Las cifras esperadas no se calculan con el mismo código que se está probando.
Las de los indicadores y los conteos salen de las tablas del [conjunto de control](04-conjunto-control.md), calculadas
a mano. Las de la extracción salen del contrato y de la estrategia de corte: la prueba lee el lote del disco y lo
compara.

## 1. Cómo se corre cada grupo

| Grupo | Comando | Dónde corre | Último resultado |
|---|---|---|---|
| Extracción | `docker compose --profile pruebas run --rm pruebas-extraccion` | Contra el OLTP de la pila principal | 2026-12-04: 9 pasan (10 s) |
| DAG | `docker compose --profile pruebas run --rm pruebas-dags` | Sin servicios | 2026-12-04: 19 pasan (7 s) |
| ETL | `docker compose --profile pruebas run --rm pruebas-etl` | Spark local, con los lotes de control | 2026-12-04: 102 pasan (~35 min) |
| Generador de rendimiento | `docker compose --profile pruebas run --rm pruebas-rendimiento` | Spark local | 2026-12-04: 16 pasan (2 min) |
| Punta a punta | `.\pruebas-e2e.ps1` o `bash pruebas-e2e.sh` | Pila desechable, que arranca con los volúmenes vacíos | 2026-12-04: 16 pasan, y 1 más tras el reinicio de CA1 (~13 min) |
| Etapa 1 (regresión) | `docker compose --profile pruebas run --rm pruebas-agenda` (y `-plataforma`, `-auditoria`) | Contra la pila principal | 2026-12-04: 368 + 314 + 125 pasan (~2 min) |

`.\pruebas.ps1` (o `bash pruebas.sh`) corre todos los grupos menos el de punta a punta, que necesita su propia pila.

## 2. Criterios de aceptación

| CA | Pruebas | E2 | Preparación | Resultado esperado | Estado |
|---|---|---|---|---|---|
| **CA1** Instalación limpia | Toda la suite de punta a punta arranca desde volúmenes vacíos: [test_pila.py](../../analitica/e2e/test_pila.py) (5 pruebas) y `test_antes_de_la_primera_carga_el_dashboard_muestra_sin_datos`. Además `test_catalogo.py::test_consultar_por_nombre_desde_una_sesion_nueva`. **Reinicio:** [test_reinicio.py](../../analitica/e2e/test_reinicio.py), en dos fases | E2-7, E2-11 | `docker compose -p medicitas-pruebas up --build` sobre volúmenes nuevos. Para el reinicio: los lotes de control aplicados, una foto guardada, y después `hive-metastore`, `spark-thrift` y `superset` detenidos y vueltos a encender, sin volver a correr `registrar-warehouse` ni `superset-init` | La pila queda sana sin pasos manuales. Antes de la primera carga, las 9 tablas existen vacías y cada gráfico responde sin filas. Una sesión nueva de Spark consulta las tablas por nombre. Tras el reinicio la foto es idéntica: tablas, filas, particiones, hechos, indicadores, gráficos y datasets de Superset, los datos de cada gráfico para `admin` y para `norte-admin` (con su RLS), y el dashboard abre | **Hecho** |
| **CA2** Recorrido real | `test_extraccion.py::test_una_cita_cancelada_despues_de_un_lote_llega_en_el_siguiente_con_version_2` cubre el tramo del OLTP al lote | E2-1, E2-2 | Una cita creada y cancelada en la base real, entre dos extracciones | La cancelación llega en el lote siguiente con `version = 2` | **Pendiente (B).** Falta el recorrido completo: crear y cancelar, o finalizar, desde la API, correr el DAG y verlo en el warehouse. Falta también la prueba separada de la reprogramación |
| **CA3** Repetición | `test_conjunto_control.py::test_ca3_repetir_un_lote_con_duplicados_deja_iguales_hechos_e_indicadores`. Al nivel del ETL: `test_versiones.py::test_repetir_un_lote_no_cambia_nada`, `test_hecho.py::test_recorrido_del_conjunto_de_control`, `test_dimensiones.py::test_repetir_un_lote_deja_las_dimensiones_iguales` y `test_publicacion.py::test_reprocesar_un_lote_viejo_no_retrocede_la_ultima_carga` | E2-5, E2-8 | Los 3 lotes de control aplicados con el DAG, y después el lote 2 otra vez. El lote 2 trae B05 duplicada, y C01 y C02 releídas en el límite del corte | 0 aplicados y ninguna partición reescrita. Hechos, consultas SQL y gráficos idénticos. 18 citas distintas, 3 en cuarentena, y el último lote sigue siendo el 3 | **Hecho** |
| **CA4** Recuperación | **Extracción:** `test_extraccion.py`: muere al escribir los archivos, muere después de renombrar, la pausa no llega en 2 s, una escritura en curso, una escritura durante la pausa y el límite inclusivo. **Lectura:** [test_lotes.py](../../analitica/etl/tests/test_lotes.py): un lote en `_tmp/`, un archivo truncado, el SHA-256, archivos de más o de menos. **Publicación:** `test_publicacion.py`: falla a mitad, reintento, falla en la carga inicial, falla después de completar. **Consultas:** `test_indicadores.py::test_durante_una_publicacion_no_devuelven_nada` | E2-2, E2-3, E2-8 | Fallas inyectadas con `FALLAR_EXTRACCION_EN=archivos\|renombrado` y `FALLAR_TRAS_ENTRADA=<n>` | Ningún lote incompleto se lee y el punto de control no avanza. Tras una falla de publicación, las consultas quedan bloqueadas hasta recuperar. La recuperación deja los mismos bytes que había antes, y ninguna cita ajena al lote desaparece | **Cubierto por pruebas de B y de A.** B confirma si quiere además una versión con el DAG real |
| **CA5** Calidad y orden | `test_conjunto_control.py::test_ca5_los_registros_invalidos_quedan_en_cuarentena_con_su_motivo` y `::test_ca5_una_version_atrasada_no_revierte_el_estado`. Al nivel del ETL: `test_calidad.py::test_cuarentena_del_lote_2`, `test_versiones.py::test_version_atrasada_no_revierte` y `::test_version_atrasada_dentro_de_la_misma_ejecucion` | E2-5, E2-8 | Lote 2: Q01 (estado desconocido), Q02 (fin antes del inicio) y Q03 (campo obligatorio nulo). Lote 3: A05 en versión 1 después de la 2 | Q01 a Q03 en `etl_cuarentena` con su motivo y la línea original, y ninguna en el hecho. A05 sigue ATENDIDA, versión 2 | **Hecho** |
| **CA6** Conciliación | `test_conjunto_control.py`: las 7 pruebas `test_ca6_*`. Al nivel de SQL: [test_indicadores.py](../../analitica/etl/tests/test_indicadores.py). Que la caché se invalide para todos los datasets: `test_cache_superset.py` | E2-9 | Los 3 lotes aplicados uno por uno con el DAG. Se consulta por Spark SQL (las 4 consultas de [11](11-indicadores.md)) y por Superset (la consulta de cada gráfico exportado) | Las tablas 4.3, 4.2 y 4.1 tras cada lote, y la 4.4 para el desglose por profesional. Andina y enero de 2027 dan "sin datos" (NULL), no 0. Con la caché llena, el lote 3 cambia el ausentismo de Norte en diciembre de 50 % a 33,33 % | **Hecho** |
| **CA7** Aislamiento | `test_pila.py::test_superset_tiene_los_datasets_y_las_cuentas_de_clinica` solo comprueba que las cuentas existen. Comprobación manual (2026-12-04, carga histórica): `san-rafael-admin` y `los-robles-admin` ven solo su clínica, y `norte-admin` no ve nada | E2-10 | Cuentas `<clínica>-admin` con su RLS | Con parámetros manipulados (filtros, otro dataset, otro dashboard, la caché de otra cuenta), una clínica no ve datos de otra | **Pendiente (B).** Falta la prueba automatizada con cuentas restringidas |
| **CA8** Regresión y medición | Etapa 1: la carrera de 8 clientes por el último espacio (`test_concurrencia.py`), `test_permisos.py` (autenticación y roles) y `test_aislamiento_i5.py` en los tres servicios. Detalle en [informe-pruebas.md](../informe-pruebas.md) | E2-12 | La misma pila, con la migración 012 aplicada | Las pruebas de la Etapa 1 siguen pasando. El experimento de optimización se reproduce con el mismo resultado | **Regresión: hecho.** **Experimento: pendiente (B)** |

## 3. Requisitos técnicos (E2)

| E2 | Diseño | Pruebas | Evidencia en la pila |
|---|---|---|---|
| **E2-1** Datos de origen | [02](02-estrategia-corte.md) §1 (migración 012), [01](01-contrato-lote-crudo.md) | `test_extraccion.py`: carga inicial, y una cancelada que llega con `version = 2` | Los `.jsonl` de cada lote en `/data/crudo/lotes/` |
| **E2-2** Incremental y punto de control | [02](02-estrategia-corte.md) §2–4 | `test_extraccion.py`: límite inclusivo, escritura en curso, escritura durante la pausa, pausa que no llega | `/data/control/extraccion_checkpoint.json` |
| **E2-3** Lotes recuperables | [01](01-contrato-lote-crudo.md), [02](02-estrategia-corte.md) §4 | `test_extraccion.py` (las dos muertes), [test_lotes.py](../../analitica/etl/tests/test_lotes.py) | `_MANIFEST.json` de cada lote (conteos y SHA-256) |
| **E2-4** Carga inicial e incremental | [02](02-estrategia-corte.md) §6, con el corte de la carga histórica de este repositorio | `test_extraccion.py::test_carga_inicial_trae_la_cita_un_manifiesto_valido_y_mueve_el_checkpoint`, `test_versiones.py::test_carga_inicial_sobre_warehouse_vacio`. De punta a punta: el lote 1 (inicial) seguido de los incrementales 2 y 3 | `etl_lote`: `L20261201T191454Z`, `INICIAL`, 1998 aplicadas |
| **E2-5** Transformaciones PySpark | [07](07-transformacion.md) | [test_calidad.py](../../analitica/etl/tests/test_calidad.py), [test_versiones.py](../../analitica/etl/tests/test_versiones.py), CA5 de punta a punta | `etl_cuarentena` |
| **E2-6** DAG | [06](06-dag.md) | [test_dag.py](../../analitica/dags/tests/test_dag.py), [test_seleccion.py](../../analitica/dags/tests/test_seleccion.py), `test_pila.py::test_una_ejecucion_manual_corre_hasta_el_final_y_reporta_cada_tarea`. En la suite de punta a punta, cada lote entra por el DAG real | La historia de ejecuciones en Airflow (http://localhost:8090), la línea JSON de cada tarea en XCom y en su log |
| **E2-7** Warehouse | [03](03-contrato-warehouse.md) | [test_dimensiones.py](../../analitica/etl/tests/test_dimensiones.py), [test_catalogo.py](../../analitica/etl/tests/test_catalogo.py), `test_publicacion.py::test_la_validacion_detecta_cada_regla` | `SHOW TABLES IN medicitas_dw` y `SHOW PARTITIONS medicitas_dw.fact_cita` desde beeline |
| **E2-8** Actualizaciones idempotentes y publicación | [05](05-publicacion-recuperacion.md), [07](07-transformacion.md) | [test_hecho.py](../../analitica/etl/tests/test_hecho.py), [test_publicacion.py](../../analitica/etl/tests/test_publicacion.py), `test_versiones.py`, CA3 y CA5 de punta a punta | `etl_publicacion` (particiones de cada publicación), `etl_ultima_carga.estado_capa` |
| **E2-9** Indicadores | [11](11-indicadores.md), [10](10-superset.md), [04](04-conjunto-control.md) | [test_indicadores.py](../../analitica/etl/tests/test_indicadores.py), CA6 de punta a punta, [test_cache_superset.py](../../analitica/dags/tests/test_cache_superset.py) | El dashboard en http://localhost:8088 y su exportación en `analitica/superset/exportacion/` |
| **E2-10** Aislamiento y privacidad | [10](10-superset.md) (roles, RLS, sin SQL Lab), [02](02-estrategia-corte.md) §5 (rol `app_extractor`) | `test_extraccion.py`: las columnas del lote son exactamente las del contrato, sin datos de pacientes. La prueba de RLS es CA7, pendiente (B) | `analitica/superset/seguridad.py` |
| **E2-11** Ejecución local | [09](09-entorno.md), [README](../../README.md#etapa-2-plataforma-analítica) | La suite de punta a punta levanta la pila desde cero. `test_pila.py`, `test_antes_de_la_primera_carga_el_dashboard_muestra_sin_datos`; persistencia tras reiniciar: [test_reinicio.py](../../analitica/e2e/test_reinicio.py) | `analitica/spark/humo_entorno.py` (las piezas se hablan); la tabla de memoria medida en 09 |
| **E2-12** Optimización medida | Pendiente (B). [08](08-rendimiento.md) describe el conjunto de datos | [test_generar.py](../../analitica/rendimiento/tests/test_generar.py) prueba el generador del conjunto, no el experimento | Pendiente |

## 4. Lo que falta

| Qué | Requisito | Quién |
|---|---|---|
| Recorrido de la API al warehouse, y reprogramación con conciliación de identidades | CA2 | B |
| Aislamiento con cuentas restringidas: filtros manipulados, otro dataset, otro dashboard, la caché | CA7, E2-10 | B |
| Experimento de optimización: 3 ejecuciones por variante, plan de Spark, informe | E2-12, CA8 | B |
