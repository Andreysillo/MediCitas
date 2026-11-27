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

El problema de una ventana sobre marcas de tiempo es la **confirmación tardía**: una transacción escribe una fila con
`actualizada_en = 10:00:01`, pero confirma a las 10:00:05. Si la extracción toma su corte a las 10:00:03, no ve esa
fila (aún no está confirmada), y el siguiente lote empieza en 10:00:03, después de su marca. La fila se pierde para
siempre.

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

Las dimensiones (clínica, profesional, servicio) se leen completas en la misma transacción, pero no se bloquean: un
profesional creado durante la extracción llega en el lote siguiente, y mientras tanto el ETL lo resuelve con un
miembro inferido.

## 4. Punto de control

El punto de control es un archivo en la zona de control (ver el contrato del lote), con el corte del último lote
listo:

```json
{ "ultimo_lote_id": "L20261201T153000Z", "ultimo_corte": "2026-12-01T15:30:00.123456Z" }
```

Orden de una extracción:

1. Leer el punto de control (si no existe, es la carga inicial).
2. Pausar, tomar corte, leer y liberar (sección 3).
3. Escribir los archivos del lote en la zona temporal.
4. Validar: los conteos y las sumas SHA-256 del manifiesto coinciden con los archivos escritos.
5. Escribir el manifiesto y renombrar la carpeta temporal a su nombre final (contrato del lote, sección 4).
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

## 7. Casos que las pruebas deben cubrir (CA4)

| Caso | Resultado esperado |
|---|---|
| Una cita cancelada después de un lote | Aparece en el siguiente con `version = 2` |
| Una cita con `actualizada_en` igual al corte anterior | Se relee, y el ETL no la duplica |
| Una transacción que escribe durante la pausa | Espera, escribe después, entra en el lote siguiente |
| La extracción muere al escribir archivos | No hay manifiesto ni carpeta final; el punto de control no avanza; el reintento repite la ventana |
| La extracción muere después de renombrar, antes del punto de control | El reintento produce otro lote con la misma ventana; el ETL deduplica por versión |
