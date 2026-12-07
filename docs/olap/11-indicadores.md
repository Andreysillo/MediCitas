# Los cuatro indicadores en Spark SQL (E2-9)

Las consultas están en [analitica/spark/consultas/](../../analitica/spark/consultas/), una por indicador. Usan las mismas
fórmulas que el dashboard ([10](10-superset.md)) y sirven para comprobarlo.

| Consulta | Qué responde | Fórmula |
|---|---|---|
| `a_citas_por_estado.sql` | Cuántas citas hay en cada estado | Conteo. `REPROGRAMADA` va aparte de `CANCELADA` |
| `b_ausentismo.sql` | Qué porcentaje de los pacientes esperados no llegó | ausentes / (atendidas + ausentes) |
| `c_cancelacion.sql` | Qué porcentaje de las citas se canceló | canceladas / (reservadas + atendidas + ausentes + canceladas) |
| `d_anticipacion.sql` | Con cuántas horas de anticipación se reserva | promedio de (atención programada − creación), sin las reprogramadas |

## Cómo se ejecutan

```bash
docker compose exec -T spark-thrift beeline -u jdbc:hive2://localhost:10000 --silent=true \
    --hivevar clinica=todas --hivevar desde=2026-11 --hivevar hasta=2026-12 --hivevar desglose=total \
    -f /opt/analitica/spark/consultas/b_ausentismo.sql
```

| Variable | Valores |
|---|---|
| `clinica` | `todas` o el identificador de una clínica (`norte`, `san-rafael`...) |
| `desde`, `hasta` | Meses de atención programada, `AAAA-MM`, ambos incluidos |
| `desglose` | `total`, `profesional` o `servicio` |

Las cuatro son obligatorias: si falta una, la consulta no devuelve filas o ignora ese desglose.

## Sin datos no es cero

| Resultado | Significado |
|---|---|
| `0.00` | Hubo citas que contar y ninguna fue ausente (o cancelada) |
| `NULL` | **Sin datos**: el denominador es cero, por ejemplo un mes sin citas o solo con reprogramadas |
| Ninguna fila en b), c) y d) | Hay una publicación en curso ([05](05-publicacion-recuperacion.md), sección 4) |

`NULLIF(denominador, 0)` convierte el cero en `NULL`, y dividir entre `NULL` da `NULL`. Para que un mes vacío también
aparezca, b), c) y d) parten de cada clínica con cada mes pedido y después buscan sus citas. En a), un mes sin citas no
tiene filas.

Cada consulta muestra también los conteos con que se calculó (por ejemplo, 1 ausente de 3): un 33 % de 3 citas no dice
lo mismo que un 33 % de 300.

## Limitaciones

- El mes es el de la **atención programada**, en la hora local de la clínica, no el de la reserva.
- Los meses recientes cambian: una cita `RESERVADA` todavía no cuenta en el ausentismo, pero sí en la cancelación.
- Una cita cuya hora ya pasó y que nadie cerró sigue `RESERVADA`, así que el ausentismo puede salir más bajo que el real.
- Los desgloses usan el nombre actual del profesional o servicio (SCD 1, [07](07-transformacion.md), sección 8).
- Son para el evaluador: no aplican seguridad por clínica. Los usuarios entran por Superset, que sí la aplica.

## Pruebas

[test_indicadores.py](../../analitica/etl/tests/test_indicadores.py), parte de `pruebas-etl`, ejecuta estos mismos archivos:

| Prueba | Qué verifica |
|---|---|
| `test_coinciden_con_el_control_tras_cada_lote` | Tablas 4.1, 4.2 y 4.3 del [conjunto de control](04-conjunto-control.md), con denominadores nulos y enero vacío (CA6) |
| `test_citas_por_estado` | Indicador a) |
| `test_filtro_*`, `test_desglose_*` | Clínica, periodo, profesional (tabla 4.4) y servicio |
| `test_solo_lee_las_particiones_del_periodo` | El plan de Spark poda las particiones de otros meses |
| `test_durante_una_publicacion_no_devuelven_nada` | El bloqueo |
