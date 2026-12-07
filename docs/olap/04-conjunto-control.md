# Conjunto de control y resultados esperados (§4, CA3, CA5, CA6)

Este es el conjunto pequeño que se verifica a mano. Son tres lotes crudos que siguen el
[contrato 1](01-contrato-lote-crudo.md) y se generan con:

```bash
python analitica/conjunto_control/generar_control.py <carpeta>
```

Los datos están escritos fila por fila en ese script, y el script solo los serializa: ejecutarlo dos veces produce los
mismos bytes. **Los resultados de este documento se calcularon a mano a partir de la tabla de la sección 2**, no con
el ETL ni con Spark: son la referencia independiente contra la que se prueban (R5).

Los lotes alimentan el ETL directamente, sin pasar por el OLTP, porque contienen casos que el OLTP no permite
(duplicados, una versión atrasada y registros inválidos). El recorrido real desde la API se prueba aparte (CA2).

## 1. Catálogo

| Clínica | Zona horaria | Profesionales | Servicios |
|---|---|---|---|
| C1 Clínica Norte | America/Costa_Rica (UTC-6) | P1 Dr. Andrés Solano (Medicina General), P2 Dra. María Jiménez (Pediatría), P6 Dra. Laura Méndez (Medicina General, solo llega en el lote 3) | S1 Consulta general (30 min), S2 Control pediátrico (30 min) |
| C2 Clínica Sur | America/Costa_Rica (UTC-6) | P3 Dr. Carlos Rojas (Medicina General), P4 Dra. Sofía Vargas (Dermatología) | S3 Consulta general (30 min), S4 Consulta dermatológica (45 min) |
| C3 Clínica Andina | America/Bogota (UTC-5) | P5 Dr. Julián Torres (Odontología) | S5 Limpieza dental (60 min) |

Los identificadores son UUID legibles: el prefijo dice qué son (`0c…` clínica, `0b…` profesional, `05…` servicio,
`0a…` cita) y el final lleva el código. Por ejemplo, la cita A05 es `0a000000-0000-0000-0000-00000000a005`.

## 2. Citas

Horas en UTC. "Mes local" es el mes de atención en la hora de la clínica, que decide la partición. La anticipación es
`inicio - creada_en` en horas.

| Cita | Clín. | Prof. | Inicio (UTC) | Mes local | Creada (UTC) | Anticip. (h) | Lote 1 | Lote 2 | Lote 3 | Estado final |
|---|---|---|---|---|---|---|---|---|---|---|
| A01 | C1 | P1 | 11-10 15:00 | 2026-11 | 11-05 15:00 | 120 | ATENDIDA v2 | | | ATENDIDA |
| A02 | C1 | P1 | 11-12 15:00 | 2026-11 | 11-10 15:00 | 48 | AUSENTE v2 | | | AUSENTE |
| A03 | C1 | P2 | 11-18 16:00 | 2026-11 | 11-16 16:00 | 48 | CANCELADA v2 | | | CANCELADA |
| A04 | C1 | P2 | 11-20 16:00 | 2026-11 | 11-14 16:00 | (144) | REPROGRAMADA v2 | | | REPROGRAMADA |
| A05 | C1 | P2 | 12-02 16:00 | 2026-12 | 11-19 12:00 | 316 | RESERVADA v1 | ATENDIDA v2 | RESERVADA v1 (atrasada) | ATENDIDA |
| A06 | C1 | P1 | **12-01 05:30** | **2026-11** | 11-24 05:30 | 168 | RESERVADA v1 | ATENDIDA v2 | | ATENDIDA |
| A07 | C1 | P1 | 12-03 15:00 | 2026-12 | 11-20 15:00 | 312 | RESERVADA v1 | CANCELADA v2 | | CANCELADA |
| A08 | C1 | P2 | 12-10 16:00 | 2026-12 | 12-05 16:00 | 120 | | RESERVADA v1 | ATENDIDA v2 | ATENDIDA |
| A09 | C1 | P1 | 12-11 15:00 | 2026-12 | 12-09 15:00 | 48 | | AUSENTE v2 | | AUSENTE |
| A10 | C1 | P6 | 12-15 15:00 | 2026-12 | 12-12 15:00 | 72 | | RESERVADA v1 | | RESERVADA |
| B01 | C2 | P3 | 11-11 14:00 | 2026-11 | 11-09 14:00 | 48 | ATENDIDA v2 | | | ATENDIDA |
| B02 | C2 | P3 | 11-13 14:00 | 2026-11 | 11-12 14:00 | 24 | ATENDIDA v2 | | | ATENDIDA |
| B03 | C2 | P4 | 11-19 15:00 | 2026-11 | 11-15 15:00 | 96 | AUSENTE v2 | | | AUSENTE |
| B04 | C2 | P4 | 12-04 15:00 | 2026-12 | 11-21 15:00 | 312 | RESERVADA v1 | CANCELADA v2 | | CANCELADA |
| B05 | C2 | P3 | 12-09 14:00 | 2026-12 | 12-01 14:00 | 192 | | ATENDIDA v2 (**2 veces**) | | ATENDIDA |
| C01 | C3 | P5 | 11-27 14:00 | 2026-11 | 11-23 14:00 | (96) | REPROGRAMADA v2 | REPROGRAMADA v2 (relectura) | | REPROGRAMADA |
| C02 | C3 | P5 | 12-07 14:00 | 2026-12 | 11-25 00:00 | 302 | RESERVADA v1 | RESERVADA v1 (relectura) | | RESERVADA |
| C03 | C3 | P5 | 12-14 14:00 | 2026-12 | 12-10 14:00 | 96 | | RESERVADA v1 | | RESERVADA |

Reprogramaciones: A05 nace de A04 y C02 nace de C01 (`cita_origen_id`). Las anticipaciones entre paréntesis no
cuentan para el indicador d) porque su estado final es REPROGRAMADA.

**Inválidos del lote 2** (los tres van a cuarentena y no llegan al hecho):

| Cita | Problema | Motivo esperado |
|---|---|---|
| Q01 | `estado = "CONFIRMADA"` | `estado_desconocido` |
| Q02 | `fin` es 30 minutos antes de `inicio` | `fin_antes_de_inicio` |
| Q03 | `clinica_id = null` | `campo_obligatorio_nulo` |

## 3. Qué prueba cada caso

| Caso | Citas | Qué se verifica | CA / E2 |
|---|---|---|---|
| Todos los estados | todas | Aparecen los cinco estados; REPROGRAMADA separada de CANCELADA | CA6, E2-9 a) |
| Reprogramación | A04→A05, C01→C02 | La original queda REPROGRAMADA, la nueva tiene `cita_origen_id`, `es_por_reprogramacion = 1` y `cita_sucesora_id` se llena en la original | CA2, E2-8 |
| Cambio de una cita existente | A05, A06, A07, B04 | Una fila del lote 1 se actualiza en el lote 2, sin crear otra | CA3, E2-8 |
| Duplicado dentro de un lote | B05 | Una sola fila en el hecho | CA3, E2-5 |
| Relectura en el límite del corte | C01, C02 | `actualizada_en` igual al corte del lote 1: llegan en los lotes 1 y 2, y quedan una sola vez | CA3, CA4, E2-2 |
| Versión atrasada | A05 en el lote 3 | Llega v1 después de v2: A05 sigue ATENDIDA con `version_aplicada = 2` | CA5, E2-5 |
| Registros inválidos | Q01, Q02, Q03 | Tres filas en `etl_cuarentena` con su motivo, ninguna en el hecho | CA5, E2-5 |
| Zona horaria | A06 | 05:30 UTC del 1 de diciembre es 23:30 del 30 de noviembre en Costa Rica: `fecha_atencion_key = 20261130` y partición `2026-11` | E2-5, E2-7 |
| Zona horaria distinta | C01 a C03 | Clínica en UTC-5: sus fechas locales se calculan con su propia zona | E2-5 |
| Miembro inferido | A10, P6 | Tras el lote 2, P6 existe en `dim_profesional` como "Pendiente" con `es_inferido = true`; tras el lote 3 tiene su nombre, `es_inferido = false` y **la misma** `profesional_key` | E2-7 |
| Denominadores nulos | C3 | Varios indicadores dan "sin datos", no cero (sección 4) | CA6, E2-9 |
| Periodo vacío | enero 2027 | Ninguna clínica tiene citas: a) sin filas; b), c) y d) sin datos | CA6 |
| Repetición de un lote | lote 2 aplicado dos veces | El hecho y los indicadores quedan idénticos | CA3 |
| Actualización del dashboard | lote 3 | Cambia el ausentismo de C1 en diciembre de 50 % a 33,33 % | CA6 |

## 4. Resultados esperados

"Sin datos" significa `NULL`: el denominador es cero. Un `0 %` es un valor real (denominador mayor que cero).

### 4.1 Tras los tres lotes (estado final)

| Clínica | Mes | a) Citas por estado | b) Ausentismo | c) Cancelación | d) Anticipación (h) |
|---|---|---|---|---|---|
| C1 | 2026-11 | ATENDIDA 2, AUSENTE 1, CANCELADA 1, REPROGRAMADA 1 | 1 / 3 = **33,33 %** | 1 / 4 = **25,00 %** | (120 + 48 + 48 + 168) / 4 = **96,00** |
| C1 | 2026-12 | ATENDIDA 2, AUSENTE 1, CANCELADA 1, RESERVADA 1 | 1 / 3 = **33,33 %** | 1 / 5 = **20,00 %** | (316 + 312 + 120 + 48 + 72) / 5 = **173,60** |
| C2 | 2026-11 | ATENDIDA 2, AUSENTE 1 | 1 / 3 = **33,33 %** | 0 / 3 = **0,00 %** | (48 + 24 + 96) / 3 = **56,00** |
| C2 | 2026-12 | ATENDIDA 1, CANCELADA 1 | 0 / 1 = **0,00 %** | 1 / 2 = **50,00 %** | (312 + 192) / 2 = **252,00** |
| C3 | 2026-11 | REPROGRAMADA 1 | **sin datos** (0 / 0) | **sin datos** (0 / 0) | **sin datos** |
| C3 | 2026-12 | RESERVADA 2 | **sin datos** (0 / 0) | 0 / 2 = **0,00 %** | (302 + 96) / 2 = **199,00** |
| todas | 2027-01 | sin filas | **sin datos** | **sin datos** | **sin datos** |

Recordatorio de fórmulas: b) ausentes / (atendidas + ausentes); c) canceladas / (reservadas + atendidas + ausentes +
canceladas); d) promedio sobre las citas que no están REPROGRAMADAS.

### 4.2 Tras el lote 2 (antes del lote 3)

Igual que 4.1, salvo C1 en diciembre, porque A08 todavía está RESERVADA:

| Clínica | Mes | a) Citas por estado | b) Ausentismo | c) Cancelación | d) Anticipación (h) |
|---|---|---|---|---|---|
| C1 | 2026-12 | ATENDIDA 1, AUSENTE 1, CANCELADA 1, RESERVADA 2 | 1 / 2 = **50,00 %** | 1 / 5 = **20,00 %** | **173,60** |

### 4.3 Tras el lote 1 (carga inicial)

| Clínica | Mes | a) Citas por estado | b) Ausentismo | c) Cancelación | d) Anticipación (h) |
|---|---|---|---|---|---|
| C1 | 2026-11 | ATENDIDA 1, AUSENTE 1, CANCELADA 1, REPROGRAMADA 1, RESERVADA 1 | 1 / 2 = **50,00 %** | 1 / 4 = **25,00 %** | (120 + 48 + 48 + 168) / 4 = **96,00** |
| C1 | 2026-12 | RESERVADA 2 | **sin datos** | 0 / 2 = **0,00 %** | (316 + 312) / 2 = **314,00** |
| C2 | 2026-11 | ATENDIDA 2, AUSENTE 1 | 1 / 3 = **33,33 %** | 0 / 3 = **0,00 %** | **56,00** |
| C2 | 2026-12 | RESERVADA 1 | **sin datos** | 0 / 1 = **0,00 %** | **312,00** |
| C3 | 2026-11 | REPROGRAMADA 1 | **sin datos** | **sin datos** | **sin datos** |
| C3 | 2026-12 | RESERVADA 1 | **sin datos** | 0 / 1 = **0,00 %** | **302,00** |

### 4.4 Desglose por profesional, C1, estado final

| Mes | Profesional | a) Citas por estado | b) Ausentismo | c) Cancelación | d) Anticipación (h) |
|---|---|---|---|---|---|
| 2026-11 | P1 Dr. Andrés Solano | ATENDIDA 2, AUSENTE 1 | 1 / 3 = **33,33 %** | 0 / 3 = **0,00 %** | (120 + 48 + 168) / 3 = **112,00** |
| 2026-11 | P2 Dra. María Jiménez | CANCELADA 1, REPROGRAMADA 1 | **sin datos** | 1 / 1 = **100,00 %** | **48,00** |
| 2026-12 | P1 Dr. Andrés Solano | AUSENTE 1, CANCELADA 1 | 1 / 1 = **100,00 %** | 1 / 2 = **50,00 %** | (312 + 48) / 2 = **180,00** |
| 2026-12 | P2 Dra. María Jiménez | ATENDIDA 2 | 0 / 2 = **0,00 %** | 0 / 2 = **0,00 %** | (316 + 120) / 2 = **218,00** |
| 2026-12 | P6 Dra. Laura Méndez | RESERVADA 1 | **sin datos** | 0 / 1 = **0,00 %** | **72,00** |

Tras el lote 2, la fila de P6 aparece con el nombre "Pendiente" y los mismos valores.

### 4.5 Conteos del pipeline

| | Lote 1 | Lote 2 | Lote 3 |
|---|---|---|---|
| Leídos (`citas.jsonl`) | 13 | 15 | 2 |
| Válidos | 13 | 12 | 2 |
| Rechazados (cuarentena) | 0 | 3 | 0 |
| Aplicados (filas del hecho insertadas o actualizadas) | 13 | 9 | 1 |
| Filas en `fact_cita` al terminar | 13 | 18 | 18 |
| Filas en `etl_cuarentena` al terminar | 0 | 3 | 3 |
| Filas reales en `dim_profesional` (sin contar la `-1`) | 5 | 6 (P6 inferido) | 6 (P6 completo) |

En el lote 2, los 12 válidos son 11 citas distintas (B05 viene dos veces). De esas, C01 y C02 llegan con la misma
versión que ya tienen, así que no cambian nada: quedan 9 aplicadas. En el lote 3, A05 llega con una versión vieja y
se descarta: queda 1 aplicada (A08).

Si el lote 2 se aplica por segunda vez, las filas aplicadas son **0** y todas las tablas de la sección 4 quedan
idénticas.
