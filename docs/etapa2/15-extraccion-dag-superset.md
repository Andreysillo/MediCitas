# Extracción, corte, DAG, Superset y seguridad: dónde está cada tema

La otra mitad del índice para el evaluador; la del ETL y el warehouse es [14](14-etl-warehouse.md).

## Arquitectura

Del OLTP al dashboard: diagrama en el [README](../../README.md#etapa-2-plataforma-analítica). Las piezas del entorno
analítico (Metastore, Thrift Server, Superset) y quién habla con quién: [09](09-entorno.md), sección 1.

## Esquema de extracción (E2-1, E2-3)

- **Qué cambió en el OLTP:** solo la migración 012, que agrega a `cita` una `version` que sube en cada cambio y
  `actualizada_en`, ambas puestas por un trigger en la misma transacción. Sin borrado físico de citas
  ([02](02-estrategia-corte.md), sección 1).
- **Qué se extrae:** las citas nuevas o modificadas, más una instantánea de clínicas, profesionales y servicios, columna
  por columna: [01](01-contrato-lote-crudo.md), sección 3. Sin pacientes ni notas clínicas (E2-10).
- **Lote listo:** un manifiesto con id, ventana, esquema, conteos y SHA-256 de cada archivo, y `estado = LISTO`. La
  carpeta aparece con su nombre final solo cuando todo está escrito y releído ([01](01-contrato-lote-crudo.md),
  sección 4). Los lotes se conservan para auditoría.

## Corte, ventana y punto de control (E2-2, E2-4)

- **Ventana** `[desde, corte]` sobre `actualizada_en`, con el límite inferior **inclusivo**: un empate con el corte
  anterior se vuelve a leer en vez de perderse, y el ETL lo descarta por versión ([02](02-estrategia-corte.md),
  sección 2). Por qué no basta el máximo id: la misma sección.
- **Transacciones concurrentes:** una reserva que escribió antes del corte pero confirma después quedaría fuera. Por eso
  el corte se toma con las escrituras pausadas un instante (`LOCK TABLE cita IN SHARE MODE` dentro de
  `extraccion_tomar_corte()`): diagrama del caso y del arreglo en [02](02-estrategia-corte.md), sección 3.
- **Punto de control:** avanza solo después de escribir, releer y validar el lote. Si algo falla antes, el siguiente
  intento repite la misma ventana. La aplicación al warehouse lleva su propio estado ([02](02-estrategia-corte.md),
  sección 4).
- **Carga histórica e incremental:** el corte del lote inicial separa las dos, sin huecos; una cita que cae en ambas se
  aplica una vez ([02](02-estrategia-corte.md), sección 6). La carga real de este repositorio: 1998 citas en el OLTP y
  1998 en el warehouse (misma sección).
- **Cuenta mínima:** `app_extractor` lee solo las columnas que necesita; no puede leer pacientes, notas ni auditoría
  ([02](02-estrategia-corte.md), sección 5).

## DAG (E2-6)

`medicitas_etl`: `recuperar` y `extraer` en paralelo → `elegir_lotes` → `transformar` → `validar` → `publicar` →
`invalidar_cache` (diagrama y tabla en [06](06-dag.md), sección 1).

| Exigencia | Cómo | Dónde |
|---|---|---|
| Programado y manual | Cada hora; arranca pausado | [06](06-dag.md), sección 5 |
| Reprocesar sin editar código | Parámetros `lotes` o `desde`/`hasta` al lanzarlo | [06](06-dag.md), sección 3 |
| Orden | Cada ejecución aplica todos los lotes pendientes, en orden de corte | [06](06-dag.md), sección 2 |
| Sin solapes | `max_active_runs = 1`, `catchup = False` | [06](06-dag.md), sección 5 |
| Reintentos y fallas visibles | Dos reintentos a los 30 s, 30 min por tarea; una falla queda en rojo y lo siguiente en `upstream_failed` | [06](06-dag.md), sección 5 |
| Métricas | Una línea JSON por tarea (leídos, válidos, rechazados, aplicados, tiempos) y `etl_lote` | [06](06-dag.md), secciones 4 y 5 |
| Contrato con el ETL | `python -m etl <fase>`, códigos de salida y JSON de resultado | [06](06-dag.md), sección 4 |

## Superset (E2-9, E2-11)

- **Dashboard:** los cuatro indicadores, la última carga y el desglose por profesional y por servicio, con filtros de
  clínica y mes de atención ([10](10-superset.md), sección 1). Las consultas Spark SQL: [11](11-indicadores.md).
- **Se crea solo** al levantar la pila: conexión, datasets, gráficos, dashboard, roles y cuentas, sin clics
  ([10](10-superset.md), sección 2).
- **Nada parcial:** los datasets devuelven 0 filas mientras la capa no está `DISPONIBLE` ([10](10-superset.md),
  sección 3).
- **Caché:** la tarea `invalidar_cache` la borra después de publicar; si fallara, todo vence a los 10 minutos
  ([10](10-superset.md), sección 5).

## Seguridad y aislamiento (E2-10)

- **Una cuenta por clínica**, con un rol de 10 permisos: ver el dashboard y usar sus filtros. Sin SQL Lab, sin editar y
  sin ver datasets ni tablas base ([10](10-superset.md), sección 4).
- **RLS en los dos datasets:** Superset agrega la regla de la clínica a toda consulta de esa cuenta. El filtro del
  dashboard no es la autorización (misma sección).
- **Qué se intentó y no pasó:** filtros manipulados, SQL inyectado, otro dataset, otro dashboard y la caché de `admin`.
  Tabla de intentos en [10](10-superset.md), sección 4; prueba automática `test_seguridad.py` (CA7).
- **Sin otra entrada al warehouse:** el Thrift Server y el metastore no tienen puerto hacia afuera
  ([09](09-entorno.md), sección 4).
- **Sin datos personales:** ni el lote crudo ni el warehouse tienen pacientes o notas ([01](01-contrato-lote-crudo.md),
  sección 3; [03](03-contrato-warehouse.md)). Credenciales solo en `.env`.

## Entorno y rendimiento (E2-11, §4)

Versiones, puertos, memoria medida (5 GB para Docker) y persistencia tras un reinicio: [09](09-entorno.md). Comandos
para levantar, cargar, correr el DAG, probar y limpiar: el [README](../../README.md#etapa-2-plataforma-analítica). El
conjunto de rendimiento (300 000 citas base, intercambiable con un lote real): [08](08-rendimiento.md).

## Pruebas

Qué prueba cubre cada requisito, con su comando y el último resultado: [12](12-matriz-trazabilidad.md).
