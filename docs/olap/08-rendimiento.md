# Conjunto de rendimiento (§4 del enunciado, E2-12)

El enunciado pide dos conjuntos reproducibles: uno pequeño de control, que se verifica a mano
([04-conjunto-control.md](04-conjunto-control.md)), y otro **generado por código para medir rendimiento**, con volumen y
semilla ajustables. Este es el segundo. Lo usa el experimento de optimización de Persona B (E2-12).

## 1. Cómo se genera

```bash
docker compose exec airflow-scheduler python /opt/analitica/rendimiento/generar_rendimiento.py \
    --citas 300000 --semilla 2026
```

Escribe una carga inicial y cuatro incrementales en `/data/rendimiento/crudo/lotes/`, **aparte de los lotes reales**
(`/data/crudo/lotes/`). El experimento corre el ETL con `DATA_ROOT=/data/rendimiento`, así que su warehouse también
queda aparte y nunca llega al dashboard. Para empezar de cero: `rm -rf /data/rendimiento` dentro del contenedor. El
generador se niega a escribir sobre un conjunto existente, para que nunca se mezclen dos semillas.

| Parámetro | Por defecto | Qué controla |
|---|---|---|
| `--citas` | 300 000 | Citas base. Las reprogramaciones agregan sus sucesoras y el ruido agrega líneas, así que el total de líneas es mayor |
| `--semilla` | 2026 | La misma semilla y los mismos parámetros producen **los mismos bytes** |
| `--clinicas` | 3 | Mínimo 3 (§4). Las zonas rotan entre Costa Rica, Bogotá y Ciudad de México |
| `--profesionales` | 8 | Por clínica, repartidos entre 4 especialidades (mínimo 4) |
| `--incrementales` | 4 | Lotes después de la carga inicial |
| `--duplicados` | 0,02 | Fracción de líneas que se repiten en su lote |
| `--atrasadas` | 0,01 | Fracción de citas cuya versión 1 vuelve a llegar en el lote siguiente al de su versión 2 |

## 2. Cómo son los datos

Imitan lo que produce el OLTP, con el trabajo que de verdad hace el ETL:

- **Línea de tiempo.** Citas entre enero de 2025 y febrero de 2027, creadas entre 1 hora y 60 días antes. La carga
  inicial tiene corte el 1 de junio de 2026 y los incrementales se reparten hasta el 1 de diciembre de 2026. Todo cae
  dentro de `dim_fecha` (2024 a 2028): si no, el ETL mandaría las citas a cuarentena (`fecha_fuera_de_rango`) y el
  experimento mediría otra cosa.
- **Versiones.** Cada cita nace con versión 1 en el lote de su creación y, si su desenlace ocurre antes del último
  corte, llega con versión 2 en el lote de ese desenlace. Si ambas caen en el mismo lote, solo viaja la 2, como en el
  extractor real. Así los incrementales **cambian citas de lotes anteriores**.
- **Desenlaces** de una cita que ya pasó: 70 % atendida, 10 % ausente, 12 % cancelada y 8 % reprogramada. Atendida y
  ausente se registran al terminar la consulta; cancelar y reprogramar ocurren entre la reserva y la cita. Una cita
  futura al último corte sigue reservada, salvo que se haya cancelado o reprogramado antes.
- **Reprogramaciones.** La original pasa a REPROGRAMADA y en el mismo instante nace su sucesora, de 1 a 14 días
  después, con `cita_origen_id`. La sucesora no se vuelve a reprogramar: en el OLTP una REPROGRAMADA siempre deja otra
  cita.
- **Profesional y servicio** siempre de la misma especialidad, como exige `profesional_servicio`.
- **Ruido**: duplicados exactos dentro de un lote y versiones atrasadas, en las fracciones de los parámetros. **Sin
  registros inválidos**: esos los cubre el conjunto de control, y el extractor real no los produce (el OLTP los impide).
- **Sin datos personales** (E2-10): nombres como "Profesional 3 de la clínica 2"; nada de pacientes.

**Lo que no imita:** no respeta que un profesional no tenga dos citas a la misma hora (I1). El ETL no lo verifica, así
que no cambia lo que se mide, pero las citas no son una agenda posible.

## 3. Intercambiable con un lote real, por construcción

El generador **no escribe archivos por su cuenta**: usa `extraccion.escribir_lote`, la misma función que el extractor
(borrador en `_tmp/`, manifiesto con conteos y SHA-256, validación releyendo del disco y `rename`). Un lote sintético y
uno real tienen la misma forma y pasan por la misma validación, y una prueba comprueba que el generador usa esa función
y no una copia.

Cada cita se genera con su propio generador aleatorio, sembrado con `(semilla, número de cita)`. Así se vuelve a generar
en cada lote sin guardarla, y la memoria no crece con el volumen: los archivos se escriben línea a línea, y la
validación los relee por pedazos de 1 MB.

## 4. Tamaño elegido: 300 000 citas base

Medido el 2026-12-01 en la máquina de desarrollo: 7,7 GB de RAM, de los que Docker (WSL) puede usar 3,7 GB. Spark corre
dentro de `airflow-scheduler`, limitado a 2 GiB.

| | 150 000 citas | **300 000 citas** |
|---|---|---|
| Líneas de citas en los 5 lotes | 174 204 | **348 573** |
| Tamaño en disco | 79,5 MB | **159 MB** |
| Tiempo del generador | 27 s | **53 s** |
| RAM máxima del generador | — | **38 MB** (escribe línea a línea) |
| `transformar` de Persona B sobre todos los lotes | 39,5 s | **46,6 s** |
| Pico de RAM del contenedor durante `transformar` | 1,96 GiB | **1,98 GiB** |

**Por qué 300 000.** El pico de memoria casi no cambia con el volumen: lo fija Spark, que reserva la memoria de su
driver (1 GB por defecto), más el caché de archivos que Linux cuenta dentro del contenedor y libera cuando la necesita.
Bajar el volumen no ahorra memoria, solo tiempo, y con menos datos las diferencias del experimento de E2-12 quedarían
dentro del ruido de la medición (el arranque de Spark ya cuesta varios segundos). 300 000 es el mayor tamaño que
`transformar` procesa en menos de un minuto en esta máquina, y es fácil de repetir tres veces por variante.

**Resultado de `transformar` con 300 000** (comprobación de que el conjunto es útil): 348 573 leídas, 0 rechazadas,
299 896 aplicadas (una por cita distinta), 5 861 repetidas (los duplicados) y 42 816 atrasadas (las versiones 1
superadas por su versión 2 dentro de la misma ejecución, más las atrasadas inyectadas). 299 896 + 5 861 + 42 816 =
348 573: nada se pierde.

**Memoria (medido el 2026-12-03, con el entorno completo).** Con el Thrift Server, el Hive Metastore y Superset
encendidos, este conjunto **no cabía** en los 3,7 GB que Docker tenía por defecto: la máquina virtual se quedaba sin
memoria y el kernel mataba la JVM del job. Con 5 GB para Docker, `transformar` completo (ya con dimensiones y
particiones del hecho) tarda **136,5 s** con toda la pila encendida, y **99,6 s** con las interfaces apagadas
([09-entorno.md](09-entorno.md), sección 5). El driver de los jobs queda en 768 MB. Con otra máquina se puede subir el
volumen con `--citas`.

## 5. Pruebas

`docker compose --profile pruebas run --rm pruebas-rendimiento` (también desde `scripts/pruebas.ps1` y `scripts/pruebas.sh`):

| Prueba | Qué verifica |
|---|---|
| `test_la_misma_semilla_*`, `test_otra_semilla_*` | Reproducible byte a byte; otra semilla da otros datos |
| `test_cada_lote_cumple_la_regla_del_consumidor_del_etl` | Cada lote pasa la verificación del ETL de B, y las ventanas encadenan |
| `test_las_columnas_son_las_del_extractor_real` | Mismas columnas y en el mismo orden que el contrato 1 |
| `test_tres_clinicas_*`, `test_aparecen_los_cinco_estados` | Lo mínimo de §4: tres clínicas, varias zonas y especialidades, todos los estados |
| `test_los_incrementales_cambian_*`, `test_hay_duplicados_*`, `test_hay_versiones_atrasadas` | El trabajo de deduplicación existe |
| `test_cada_reprogramada_tiene_su_sucesora_*` | Ninguna reprogramada queda sin sucesora, y la sucesora nace en la misma transacción |
| `test_las_fechas_caen_dentro_de_dim_fecha_*` | Todo dentro de `dim_fecha`, y cada cambio dentro de la ventana de su lote |
| `test_el_etl_de_b_lo_lee_sin_rechazos` | El `transformar` real lee los lotes, no rechaza nada y aplica una fila por cita distinta |
| `test_escribe_con_la_misma_funcion_que_el_extractor` | El generador reutiliza la escritura del extractor |
