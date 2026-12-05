# Optimización medida (E2-12, CA8)

**Resumen.** La fase `transformar` leía e interpretaba dos veces el archivo de citas de cada lote: una vez para las
citas válidas y otra para las rechazadas. Ahora lo hace una sola vez. Con las dos variantes medidas en las mismas
condiciones, la optimizada usa entre un 10 % y un 15 % menos CPU de Spark y produce exactamente el mismo resultado. El
tiempo total baja solo un 3 %. En el incremental la diferencia es consistente: la optimizada ganó los 5 pares. En la carga
inicial queda dentro del ruido de la medición.

| Pieza | Dónde |
|---|---|
| El cambio | [calidad.py](../../analitica/etl/etl/calidad.py) (`_separar`) y [transformar.py](../../analitica/etl/etl/transformar.py) (`MATERIALIZAR_CITAS`) |
| El experimento | [analitica/experimento/medir.py](../../analitica/experimento/medir.py) |
| Los resultados crudos (cada corrida, con su huella) | [experimento/resultados.json](experimento/resultados.json) |

## 1. Cómo se encontró el cuello de botella

Se perfiló `transformar` sobre el conjunto de rendimiento ([08](08-rendimiento.md): 300 000 citas, semilla 2026). Las
etapas de Spark se ordenaron por el tiempo de CPU de sus tareas, leído de la API de la interfaz de Spark. Dos etapas
leían el archivo de citas completo (110 MB y 228 925 líneas) y eran las dos más caras de la carga inicial:

| Etapa | Qué hace | Lee | CPU de tareas |
|---|---|---|---|
| 3 | escribir `etl_cuarentena` (rechazadas) | `citas.jsonl` completo | 59,0 s |
| 9 | contar las clasificadas (válidas) | `citas.jsonl` completo, otra vez | 44,7 s |

**La causa, en el plan.** `calidad._separar` saca las válidas y las rechazadas del mismo DataFrame con dos filtros. Sin
materializar, Spark ejecuta el plan completo para cada una: lectura, `from_json`, `json_tuple`, normalización, zona
horaria y reglas. En el plan físico de cada rama aparece su propio `FileScan text ... citas.jsonl`. El `persist()` de
`transformar` estaba sobre los resultados finales (rechazos y clasificadas), no sobre la parte que comparten.

**La mejora.** Materializar el resultado de la validación (`persist()`) antes de separarlo. Con eso, las dos ramas parten de
un `InMemoryTableScan` y el archivo se interpreta una sola vez. En el caché, la línea original (`registro`) se conserva
solo en las rechazadas: guardarla en todas costaría tanta memoria como el archivo, y el driver tiene 768 MB.

**Lo que se descartó, con medición.**
- **Cortar el linaje de `clasificadas` con `localCheckpoint()`.** La hipótesis era que Spark replanea un plan muy largo en
  cada acción. Con el linaje cortado, la fase de dimensiones tardó lo mismo (5,0 s contra 5,1 s).
- **La fase de dimensiones.** Tarda de 5 a 7 s con unas decenas de filas, pero sus trabajos de Spark duran menos de 0,3 s
  cada uno. El resto es el costo fijo de planear cada escritura (cProfile: 1,5 s por escritura). Es un costo que no crece
  con los datos, así que no se tomó como cuello de botella.

## 2. Diseño del experimento

| Qué | Cómo |
|---|---|
| Variantes | `dos_lecturas` (la versión inicial, `MATERIALIZAR_CITAS = False`) y `una_lectura` (la optimizada). El interruptor existe solo para reproducir la versión inicial sin editar código |
| Datos | El conjunto de rendimiento, generado por el mismo script en cada corrida del experimento: los mismos bytes |
| Escenarios | **Carga inicial:** el lote 1 (228 925 líneas) sobre un warehouse vacío. **Incremental:** el lote 2 (29 893 líneas) sobre el warehouse con el lote 1 publicado |
| Configuración | La del DAG: `spark-defaults.conf`, con el driver de 768 MB y Spark en modo local |
| Repeticiones | 5 por variante y escenario (el mínimo es 3), más 1 calentamiento por variante que se descarta |
| Orden | Alternado (A B, B A, A B…): cada repetición es un par medido en el mismo momento |
| Aislamiento | Cada corrida es un proceso nuevo, con la JVM en frío, como cada tarea del DAG. El staging se borra al empezar cada corrida |
| Equivalencia | Al terminar cada corrida se calcula una huella de todo el staging: por tabla, las filas y la suma de un hash de cada fila, sin las columnas con la hora de la corrida (`detectado_en`, `cargado_en`), más `metricas.json`. Si alguna corrida difiere, el experimento falla |
| Máquina | Intel Core i5-13420H (12 hilos), 7,7 GB de RAM, Windows 11, Docker Desktop (WSL 2) con 8 CPU visibles. Con la pila de MediCitas apagada. Si el equipo se suspende a mitad, las corridas salen más lentas: hay que mantenerlo despierto y conectado a la corriente |

```bash
docker compose run --rm --entrypoint python -v ./docs/etapa2/experimento:/resultados pruebas-rendimiento \
    /opt/analitica/experimento/medir.py --salida /resultados          # por defecto 3 repeticiones; aquí se usaron 5
```

Tarda unos 35 minutos con 5 repeticiones. No toca los volúmenes de la pila ni necesita que esté encendida.

## 3. Resultados (2026-12-05)

Medianas de 5 corridas, con el rango entre paréntesis:

| | Carga inicial: dos lecturas | Carga inicial: una lectura | Incremental: dos lecturas | Incremental: una lectura |
|---|---|---|---|---|
| Lecturas completas del archivo de citas | 2 | **1** | 2 | **1** |
| CPU de las etapas que lo leen (s) | 99,8 (83,6–100,9) | **70,5** (63,5–75,7) | 15,6 (14,7–16,4) | **10,6** (10,5–11,4) |
| CPU de todas las tareas de Spark (s) | 210,6 (188,3–215,4) | **188,4** (169,6–191,2) | 60,1 (56,2–61,3) | **51,1** (49,5–51,4) |
| Tiempo de `transformar` (s) | 66,8 (59,1–67,0) | **64,8** (60,1–66,8) | 45,2 (43,9–46,1) | **43,7** (43,0–44,0) |
| Resultado | idéntico en las 12 corridas | | idéntico en las 12 corridas | |

| | Carga inicial | Incremental |
|---|---|---|
| Menos CPU de Spark | 10,5 % | 15,0 % |
| Menos tiempo total | 3,1 % | 3,3 % |
| Diferencia de tiempo en cada par | −2,7 %, 3,1 %, 0,4 %, 2,8 %, 10,0 % | 4,5 %, 1,0 %, 3,4 %, 4,9 %, 2,6 % |
| Pares en que ganó la optimizada | 4 de 5 | 5 de 5 |
| Prueba de signos exacta (una cola) | p = 0,19 | p = 0,031 |

## 4. Interpretación

- **El trabajo bajó lo esperado.** La segunda lectura costaba entre 30 y 45 s de CPU en la carga inicial. La versión
  optimizada hace en una sola etapa más pesada (70 s) lo que antes estaba en dos (100 s).
- **El tiempo total casi no se mueve, y es lo esperado.** Las etapas que leen el archivo reparten su trabajo en 7 tareas,
  en paralelo en 8 núcleos: 30 s de CPU ahorrados son unos 4 s de reloj. Y buena parte de los 45 a 65 s no depende de los
  datos. Cada corrida es una JVM nueva, cuyo código todavía no está compilado (el tiempo se mide desde que existe la sesión
  de Spark, así que no incluye arrancarla), y el driver tiene que planear uno por uno unos 65 trabajos de Spark. Con la JVM
  ya caliente, el mismo incremental tarda unos 23 s, de los que los trabajos suman unos 15 (el perfil de la sección 1).
- **Lo que sí se puede afirmar.** En el incremental, el caso de cada hora, la optimizada fue más rápida en los 5 pares
  (p = 0,031). En la carga inicial ganó 4 de 5, pero con una diferencia del mismo tamaño que el ruido: no se puede afirmar
  que sea más rápida en reloj, solo que gasta menos CPU.
- **Dónde sí ayuda.** La CPU liberada importa cuando la máquina está compartida, como en el `airflow-scheduler`, con
  Superset, el Thrift Server y el metastore al lado: la pila completa queda cerca de su límite de memoria y CPU
  ([09](09-entorno.md), sección 5).

**Caché, calentamiento y dispersión.**
- **Calentamiento.** La primera corrida de cada variante se descarta. Deja los archivos del lote en el caché del sistema
  operativo, para que ninguna variante pague la lectura del disco y la otra no. Dentro de cada corrida no hay
  calentamiento posible: cada una es una JVM nueva, como en el DAG.
- **El caché de Spark es justamente la variable que se mide.** Cada corrida libera sus cachés al terminar y es un proceso
  aparte, así que ninguna aprovecha el caché de otra.
- **Dispersión.** De 2 % a 12 % entre corridas de la misma variante, del mismo orden que la mejora en reloj. Por eso se
  alternan las variantes y se comparan por pares: si la máquina se pone más lenta un rato, afecta a las dos variantes del
  par por igual.
- **Tandas anteriores.** Una primera tanda de 3 repeticiones sirvió para ajustar las métricas: el total de bytes leídos no
  distinguía las lecturas del archivo de citas, porque las etapas de las dimensiones también reportan decenas de MB. Las
  dos tandas siguientes, de 5 repeticiones, se descartaron porque la máquina no estuvo en
  las mismas condiciones. En una, la carga inicial varió entre 63 y 136 s. En la otra, el equipo se suspendió a mitad:
  el incremental tardó de 64 a 80 s, cuando en condiciones normales tarda de 43 a 46. En las dos, las variantes dieron
  resultados idénticos y la optimizada leyó el archivo una sola vez. La tanda de este informe tardó 30 minutos seguidos,
  lo que suman sus corridas más la generación de los datos: el equipo no se suspendió.

## 5. Límites

- **Una sola máquina y un solo tamaño de datos.** Con lotes más grandes, la parte proporcional a los datos pesa más y la
  mejora en reloj debería crecer; no se midió.
- **Más memoria.** La optimizada guarda en caché las citas validadas durante la fase. Con 229 mil líneas cupo sin
  problemas en el driver de 768 MB. Con lotes mucho más grandes, Spark escribe a disco lo que no quepa
  (`MEMORY_AND_DISK`): el resultado no cambia, pero la ganancia se reduce.
- **La huella de equivalencia** es una suma de hashes de 64 bits por tabla. Dos staging distintos con la misma huella
  exigirían una colisión, que en la práctica no ocurre, pero no es una comparación fila por fila.
- **El costo fijo de planear cada escritura** (la fase de dimensiones, sección 1) queda como el siguiente candidato. Bajarlo
  exige escribir menos veces, no leer menos datos.
