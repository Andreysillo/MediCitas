# ETL y warehouse: dónde está cada tema

Índice para el evaluador de la parte del ETL de Spark y del warehouse. Cada tema que pide la entrega (§7: modelo y
diccionario, particionamiento, ubicaciones, validaciones, publicación, informe de rendimiento) tiene aquí su respuesta
corta y el enlace a su detalle.

## ETL: de los lotes crudos al staging

Cuatro comandos, uno por tarea del DAG: `recuperar`, `transformar`, `validar` y `publicar` (`python -m etl <fase>`,
[06](06-dag.md), sección 4). Cada uno se puede repetir desde cero.

- **Solo lotes completos.** Manifiesto `LISTO`, conteos y SHA-256 iguales a los del disco; un lote dañado detiene la
  ejecución en vez de saltarse ([07](07-transformacion.md), sección 1).
- **Nada se pierde sin rastro.** Esquema explícito; cada inválido va a `etl_cuarentena` con el primero de 13 motivos y su
  línea original, y se comprueba `leídos = válidos + rechazados` (07, secciones 2 a 4).
- **Hora local de la clínica** para las fechas y el mes de partición (07, sección 5).
- **Un duplicado o una versión vieja no cambian nada.** Gana la versión mayor, y solo si supera la `version_aplicada` ya
  publicada: funciona entre ejecuciones, no solo dentro de un DataFrame (07, sección 6).

## Modelo dimensional y diccionario

Una estrella: `fact_cita` (una fila por cita de una clínica, snapshot acumulativo) con `dim_clinica`, `dim_profesional`,
`dim_servicio` y `dim_fecha` en tres roles (creación, atención programada, cierre).

| Qué | Dónde |
|---|---|
| Diagrama del modelo, granularidad, medidas | [03](03-contrato-warehouse.md), inicio |
| **Diccionario** de las 9 tablas, columna por columna | [03](03-contrato-warehouse.md), secciones 2 a 4 |
| Claves sustitutas estables y SCD 1 (y qué historia se pierde) | [07](07-transformacion.md), sección 8 |
| Política para dimensiones aún no disponibles: miembro inferido; clínica a cuarentena | [03](03-contrato-warehouse.md), sección 2, y [07](07-transformacion.md), sección 8 |
| El DDL que se ejecuta en Hive Metastore | [medicitas_dw.sql](../../analitica/spark/ddl/medicitas_dw.sql) |

## Particionamiento y ubicaciones Parquet

`fact_cita` se particiona por **mes de atención programada en la hora local de la clínica** (`anio_mes_atencion`):

- Es el periodo de los cuatro indicadores. Spark poda los demás meses, como comprueba
  `test_indicadores.py::test_solo_lee_las_particiones_del_periodo`.
- Con el conjunto de rendimiento quedan unas 12 000 citas por partición, en un archivo cada una. Por día serían
  particiones de unas 400 filas.
- Cada lote reescribe **solo** las particiones afectadas: el mes nuevo y el anterior de cada cita que cambia ([07](07-transformacion.md), sección 9).

Las rutas, con `_staging/` y `_respaldo/`, están en [03](03-contrato-warehouse.md), sección 1.

## Validaciones de integridad

Unicidad del hecho y de las dimensiones, referencias (incluidas `-1` e inferidas), obligatorios, una bandera por fila y
conservación: [03](03-contrato-warehouse.md), sección 5. Si una falla, no se publica.

## Publicación y recuperación

Staging validado, diario en disco, consultas bloqueadas mientras se intercambian las carpetas, respaldo de lo
reemplazado y un único punto sin retorno. Ante una falla se revierte. El protocolo completo, con su diagrama de estados y
las pruebas de CA4, está en [05](05-publicacion-recuperacion.md).

## Informe de rendimiento

`transformar` interpretaba dos veces el archivo de citas de cada lote; ahora una. Con 5 corridas por variante:

- de 10 % a 15 % menos CPU de Spark;
- 3 % menos tiempo de reloj;
- el mismo resultado en las 24 corridas.

Condiciones, resultados crudos, dispersión y límites: [13](13-optimizacion.md).

## Pruebas

Qué prueba cubre cada requisito, con su comando y el último resultado: [12](12-matriz-trazabilidad.md).
