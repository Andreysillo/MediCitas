# Estrategia de corte y punto de control (E2-1, E2-2, E2-3, E2-4)

Este documento define cómo la extracción decide qué citas leer en cada lote, cómo evita huecos y cuándo avanza el
punto de control. El formato de lo que produce está en [01-contrato-lote-crudo.md](01-contrato-lote-crudo.md).

## 1. Cambios al OLTP (migración 012)

La tabla `cita` no registra cuándo cambia de estado: solo `cancelada_en` existe, y ATENDIDA, AUSENTE y REPROGRAMADA no
dejan marca. Sin una marca de actualización no hay forma de saber qué citas cambiaron desde el último lote.

```sql
-- 012: versión y marca de actualización de la cita, para la extracción incremental de la Etapa 2.
ALTER TABLE cita
    ADD COLUMN version        integer     NOT NULL DEFAULT 1,
    ADD COLUMN actualizada_en timestamptz NOT NULL DEFAULT clock_timestamp();

-- Citas existentes: su última modificación conocida.
UPDATE cita SET actualizada_en = COALESCE(cancelada_en, creada_en);
```

Y en `cita_proteger()` (migración 007), justo antes de `RETURN NEW;`:

```sql
    NEW.version        := OLD.version + 1;
    NEW.actualizada_en := clock_timestamp();
```

Notas:

- El `UPDATE` de la migración se ejecuta **antes** de crear o reemplazar el trigger, o el trigger lo rechazaría para
  las citas que ya no están RESERVADAS. Si el trigger ya existe, la migración lo deshabilita
  (`ALTER TABLE cita DISABLE TRIGGER cita_protegida`), actualiza y lo vuelve a habilitar.
- Se usa `clock_timestamp()` y **no** `now()`. `now()` es la hora en que *empezó* la transacción; `clock_timestamp()`
  es la hora en que se escribe la fila. La sección 3 explica por qué esa diferencia importa.
- Las dos columnas se mantienen en la misma transacción de negocio que cambia la cita, como pide E2-1.
- Como una cita solo cambia mientras está RESERVADA (trigger 007), tiene a lo sumo dos versiones: 1 al nacer y 2 al
  pasar a su estado final.
- La migración que crea las columnas debe darle permisos al rol de extracción (ver sección 5), siguiendo la regla de la
  migración 011.
- No hay borrado físico de citas: ningún rol tiene `DELETE` sobre `cita`.
- **Citas anteriores a la 012.** Las que ya estaban en un estado final quedan con `version = 1`, y las de la semilla
  también (la semilla apaga el trigger para fabricar su historia). Para el ETL, una cita en estado final con
  `version = 1` tiene un **cierre desconocido**: no se sabe cuándo cambió, y su `actualizada_en` no es esa fecha.

## 2. La ventana de cada lote

Cada lote cubre la ventana `[desde, corte]` sobre `actualizada_en`:

```sql
SELECT ... FROM cita
WHERE actualizada_en >= :desde      -- se omite en la carga inicial
  AND actualizada_en <= :corte
ORDER BY actualizada_en, id;
```

- `desde` es el `corte` del último lote **validado** (el punto de control).
- `corte` se toma con `clock_timestamp()` en la misma transacción que lee, después de pausar las escrituras.
- El límite inferior es **inclusivo** a propósito. Una cita con `actualizada_en` exactamente igual al corte anterior se
  vuelve a leer en vez de perderse. Esa relectura es inofensiva: el ETL deduplica por `(cita_id, version)` y nunca
  aplica una versión menor o igual a la ya aplicada (E2-5, E2-8). Así se resuelven los empates sin desempatar por `id`.

### Por qué no basta el máximo identificador

Los `id` son UUID y no tienen orden. Aunque lo tuvieran, una cita existente que se cancela no cambia de `id`: avanzar
por el máximo identificador perdería todas las cancelaciones y desenlaces. Por eso la ventana va sobre
`actualizada_en`, que cambia en cada versión.

## 3. Corte consistente y transacciones concurrentes

El problema de una ventana sobre marcas de tiempo es la **confirmación tardía**:

```mermaid
sequenceDiagram
    participant R as Reserva
    participant C as Tabla cita
    participant E as Extractor
    R->>C: 10:00:01 escribe la fila (actualizada_en = 10:00:01), sin confirmar
    E->>C: 10:00:03 corte; lee la ventana
    Note over E: la fila no está confirmada: no la ve
    R->>C: 10:00:05 COMMIT
    E->>C: siguiente lote: actualizada_en >= 10:00:03
    Note over E: 10:00:01 queda antes del nuevo desde: la fila se pierde para siempre
```

El enunciado permite pausar brevemente las escrituras. La extracción lo hace así:

```sql
BEGIN;                                   -- READ COMMITTED, el nivel por defecto
SELECT extraccion_tomar_corte();         -- LOCK TABLE cita IN SHARE MODE; devuelve clock_timestamp()
SELECT ... FROM cita WHERE ...;          -- citas de la ventana
SELECT ... FROM clinica ...;             -- instantáneas de las dimensiones
COMMIT;                                  -- libera la pausa
```

Por qué no hay huecos:

1. `SHARE MODE` choca con el `ROW EXCLUSIVE` que toma cualquier `INSERT` o `UPDATE`. El bloqueo **espera** a que
   terminen las transacciones que ya estaban escribiendo en `cita`, y mientras se mantiene, ninguna nueva puede
   escribir.
2. Cuando la extracción obtiene el bloqueo, toda fila ya escrita está confirmada. Recién entonces toma el corte, así
   que todo `actualizada_en <= corte` es visible.
3. Una transacción que quería escribir durante la pausa queda en espera y escribe después del `COMMIT`. Como el trigger
   usa `clock_timestamp()`, su marca es la hora real de escritura, posterior al corte, y cae en el lote siguiente.
   Con `now()` tendría la hora de inicio de su transacción, anterior al corte, y se perdería: por eso la migración
   usa `clock_timestamp()`.

Dos detalles que el código debe respetar:

- **Nada de `REPEATABLE READ`.** En ese nivel la instantánea se toma al primer `SELECT`, que es el que espera el
  bloqueo, y quedarían fuera las transacciones por las que esperó. Con `READ COMMITTED` cada consulta ve lo confirmado
  hasta ese momento, y como las escrituras están pausadas, todas ven el mismo estado.
- **La pausa dura solo las consultas.** Los archivos se escriben después del `COMMIT`. Las reservas esperan unos
  milisegundos y continúan: el OLTP nunca se detiene.

**Primero las citas, después las dimensiones.** Las dimensiones (clínica, profesional, servicio) se leen completas en
la misma transacción, después de las citas, y no se bloquean. El orden importa: una cita solo puede confirmarse si su
profesional, su servicio y su clínica ya estaban confirmados (claves foráneas), y con `READ COMMITTED` la consulta
posterior los ve. Así, **toda dimensión que una cita del lote referencia viene en el mismo lote**, y en el flujo real
el ETL nunca necesita un miembro inferido. El miembro inferido sigue existiendo como política para lo que no venga del
extractor (por ejemplo, el profesional P6 del conjunto de control).

## 4. Punto de control

El punto de control es un archivo en la zona de control (ver el contrato del lote), con el corte del último lote
listo:

```json
{ "ultimo_lote_id": "L20261201T153000Z", "ultimo_corte": "2026-12-01T15:30:00.123456Z" }
```

Orden de una extracción:

1. Leer el punto de control (si no existe, es la carga inicial).
2. Pausar, tomar corte, leer y liberar (sección 3).
3. Escribir los archivos del lote y su manifiesto en la zona temporal.
4. Validar: los conteos y las sumas SHA-256 del manifiesto coinciden con los archivos releídos del disco.
5. Renombrar la carpeta temporal a su nombre final (contrato del lote, sección 4).
6. **Solo entonces** reemplazar el punto de control, escribiendo un archivo temporal y renombrándolo.

Si la extracción falla en cualquier paso antes del 6, el punto de control no se movió: el siguiente intento repite la
misma ventana desde el mismo `desde`. Se admiten relecturas, nunca pérdidas silenciosas (E2-3).

### Extracción y aplicación son estados distintos

El punto de control de **extracción** dice qué ya se leyó del OLTP. Que un lote esté listo no significa que esté en el
warehouse. La **aplicación** al warehouse lleva su propio estado en `etl_lote.estado_aplicacion`
([03-contrato-warehouse.md](03-contrato-warehouse.md)): el ETL toma los lotes listos y no aplicados, en orden de
corte. Si la carga falla, el lote sigue listo y se reintenta sin volver a extraer.

## 5. Cuenta de extracción con permisos mínimos

```sql
CREATE ROLE app_extractor NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;

GRANT SELECT (id, clinica_id, profesional_id, servicio_id, estado, inicio, fin, creada_en,
              cancelada_en, cita_origen_id, version, actualizada_en) ON cita TO app_extractor;
GRANT SELECT (id, nombre, identificador, zona_horaria) ON clinica TO app_extractor;
GRANT SELECT (id, clinica_id, usuario_id, especialidad_id, activo) ON profesional TO app_extractor;
GRANT SELECT (id, nombre) ON usuario TO app_extractor;
GRANT SELECT (id, clinica_id, nombre, duracion_minutos, especialidad_id, activo) ON servicio TO app_extractor;
GRANT SELECT (id, nombre) ON especialidad TO app_extractor;
```

- **Sin acceso** a `paciente`, `nota_clinica`, `registro_auditoria`, `motivo_cancelacion`, `creada_por` ni
  `cancelada_por`. La capa analítica no puede copiar lo que la cuenta no puede leer (E2-10).
- `LOCK TABLE ... IN SHARE MODE` exige `UPDATE` sobre la tabla, que el extractor no debe tener. Por eso el bloqueo vive
  en una función `SECURITY DEFINER`, de la que el extractor solo recibe `EXECUTE`:

```sql
CREATE FUNCTION extraccion_tomar_corte() RETURNS timestamptz
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public
AS $$
BEGIN
    LOCK TABLE cita IN SHARE MODE;   -- se mantiene hasta el fin de la transacción que llama
    RETURN clock_timestamp();
END $$;

REVOKE ALL ON FUNCTION extraccion_tomar_corte() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION extraccion_tomar_corte() TO app_extractor;
```

- La contraseña se habilita en `aplicar.sh` desde el `.env`, igual que los roles de la Etapa 1
  (`EXTRACTOR_DB_PASSWORD`).

**Paciencia del extractor: `lock_timeout = 2s`, fijado en el rol.** Mientras el extractor *espera* la pausa (porque
una transacción larga todavía escribe en `cita`), PostgreSQL pone en fila detrás de él a las reservas nuevas, y los
servicios abandonan una espera a los 5 s (`lock_timeout` de `medicitas_comun/app.py`). Con 2 s, el extractor se rinde
antes que las reservas: falla con `55P03` (`lock_not_available`), no escribe nada, el punto de control no se mueve y
Airflow lo reintenta. Mejor que falle una extracción a que fallen reservas. Va en el rol (`ALTER ROLE ... SET`) y no en
el código, así aplica a toda sesión del extractor.

## 6. Carga inicial y paso a incremental (E2-4)

La carga inicial es el primer lote con el mismo mecanismo: sin `desde`, con `tipo = "INICIAL"` en el manifiesto.

- **Corte entre ambas cargas:** el `corte` del lote inicial. Todo lo modificado hasta ese instante entra en la carga
  inicial; todo lo posterior, en los incrementales.
- **Huecos:** no hay, porque el primer incremental empieza exactamente en ese corte (límite inclusivo) y la pausa de
  la sección 3 garantiza que nada confirmado antes del corte quede fuera.
- **Registros en las dos cargas:** una cita con `actualizada_en` igual al corte aparece en ambas. El ETL la aplica una
  sola vez, porque la segunda llega con la misma versión.
- La pausa de escrituras es la misma que en los incrementales. Si la carga inicial es grande, la pausa dura lo que tarde
  la consulta; se puede detener la API durante la carga inicial si se prefiere, pero no es necesario.

### La carga histórica de este repositorio

| | |
|---|---|
| Lote | `L20261201T191454Z`, `tipo = "INICIAL"`, extraído por el DAG el 2026-12-01 |
| **Corte** | **`2026-12-01T19:14:54.486324Z`**: el primer incremental empieza aquí (`actualizada_en >= corte`) |
| Contenido | 1998 citas (todas con `version = 1`), 3 clínicas, 11 profesionales, 16 servicios |
| Aplicada al warehouse | 2026-12-04, con el DAG (`extraer = false`, `lotes = ["L20261201T191454Z"]`), en 6,5 min |
| Resultado | 1998 leídas, 1998 válidas, 0 en cuarentena, 1998 aplicadas, 0 miembros inferidos; particiones `2026-10` y `2026-11`. `etl_lote` la registra como `APLICADO` con el `dag_run_id` de la ejecución |

Se comprobó después de aplicarla:
- Una sesión nueva del Thrift Server cuenta 1998 filas y 1998 `cita_id` distintos en `fact_cita`.
- En Superset, `admin` ve las 3 clínicas (612 + 468 + 918 = 1998). `san-rafael-admin` y `los-robles-admin` ven solo la
  suya, y `norte-admin`, que es del conjunto de control, no ve nada.
- La última carga que muestra el dashboard es este lote.

Antes de aplicarla, el warehouse de la pila principal tenía el conjunto de control, cargado para armar el dashboard.
Se borró con `DROP DATABASE medicitas_dw CASCADE`, que también borra los Parquet, y las tablas se volvieron a crear
vacías con `python -m etl registrar`. Los lotes crudos y el punto de control no se tocaron.

## 7. Casos que las pruebas deben cubrir (CA4)

| Caso | Resultado esperado |
|---|---|
| Una cita cancelada después de un lote | Aparece en el siguiente con `version = 2` |
| Una cita con `actualizada_en` igual al corte anterior | Se relee, y el ETL no la duplica |
| Una transacción que escribe durante la pausa | Espera, escribe después, entra en el lote siguiente |
| La extracción muere al escribir archivos | No hay manifiesto ni carpeta final; el punto de control no avanza; el reintento repite la ventana |
| La extracción muere después de renombrar, antes del punto de control | El reintento produce otro lote con la misma ventana; el ETL deduplica por versión |
| Una transacción larga retiene `cita` más de 2 s | El extractor desiste (`55P03`), no escribe nada y el punto de control no se mueve |

Las dos muertes se provocan de forma reproducible con `FALLAR_EXTRACCION_EN=archivos` (después de escribir los
`.jsonl`, antes del manifiesto) y `FALLAR_EXTRACCION_EN=renombrado` (después de renombrar, antes del punto de
control). Esa variable solo la leen las pruebas.
