-- 012: lo que necesita la extracción incremental de la Etapa 2 (E2-1, E2-2, E2-10).
-- Diseño completo y por qué: docs/etapa2/02-estrategia-corte.md.
--
--   1. `cita.version` y `cita.actualizada_en`: qué citas cambiaron desde el último lote, y en qué orden.
--   2. El trigger de 007 las mantiene en la misma transacción que cambia la cita.
--   3. `extraccion_tomar_corte()`: pausa las escrituras de `cita` para tomar un corte sin huecos.
--   4. El rol `app_extractor`, que solo lee lo que la capa analítica puede tener (sin datos de pacientes).
--
-- Fuera de esto, la Etapa 1 queda intacta: las rutas no cambian y ningún rol de la 011 gana ni pierde permisos.

-- ---------- 1. Columnas ----------
-- `actualizada_en` entra sin NOT NULL ni DEFAULT para poder llenarla primero: así la tabla se reescribe una sola vez.
ALTER TABLE cita
    ADD COLUMN version        integer NOT NULL DEFAULT 1 CHECK (version >= 1),
    ADD COLUMN actualizada_en timestamptz;

-- Citas que ya existían: su última modificación conocida. ATENDIDA, AUSENTE y REPROGRAMADA no dejaban marca, así que
-- quedan con su creación; todas caen igual en la carga inicial, que no tiene límite inferior.
-- El trigger de 007 rechaza cualquier UPDATE sobre una cita que ya no está RESERVADA, así que se apaga solo para esto.
-- Es seguro: aplicar.sh corre este archivo en UNA transacción, y ALTER TABLE toma un bloqueo exclusivo sobre `cita`
-- hasta el COMMIT, así que ninguna otra sesión escribe mientras el trigger está apagado.
ALTER TABLE cita DISABLE TRIGGER cita_protegida;
UPDATE cita SET actualizada_en = COALESCE(cancelada_en, creada_en);
ALTER TABLE cita ENABLE TRIGGER cita_protegida;

-- clock_timestamp() y NO now(): now() es la hora en que EMPEZÓ la transacción, y una reserva que empezó antes de un
-- corte pero confirmó después quedaría con una marca anterior al corte y ningún lote la leería
-- (docs/etapa2/02-estrategia-corte.md, sección 3).
ALTER TABLE cita
    ALTER COLUMN actualizada_en SET NOT NULL,
    ALTER COLUMN actualizada_en SET DEFAULT clock_timestamp();

-- ---------- 2. El trigger de 007 también mantiene las dos columnas ----------
-- Es la misma función de 007 (mismas reglas, mismos mensajes) más las dos líneas del final. Como todo cambio de una cita
-- pasa por este trigger, la versión sube en la MISMA transacción de negocio que cambia el estado (E2-1), sin tocar el
-- código de las rutas. Y como solo una cita RESERVADA admite cambios, una cita tiene a lo sumo dos versiones.
CREATE OR REPLACE FUNCTION cita_proteger() RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF OLD.estado <> 'RESERVADA' THEN
        RAISE EXCEPTION 'Una cita en estado % no admite cambios', OLD.estado
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cita_transicion_permitida';
    END IF;

    IF (NEW.clinica_id, NEW.paciente_id, NEW.profesional_id, NEW.servicio_id, NEW.inicio, NEW.fin,
        NEW.creada_por, NEW.creada_en, NEW.cita_origen_id)
       IS DISTINCT FROM
       (OLD.clinica_id, OLD.paciente_id, OLD.profesional_id, OLD.servicio_id, OLD.inicio, OLD.fin,
        OLD.creada_por, OLD.creada_en, OLD.cita_origen_id) THEN
        RAISE EXCEPTION 'Los datos de una cita no se editan: se reprograma'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cita_datos_inmutables';
    END IF;

    -- Se asignan aquí, no se confía en lo que traiga el UPDATE: nadie puede fijar una versión a mano.
    NEW.version        := OLD.version + 1;
    NEW.actualizada_en := clock_timestamp();

    RETURN NEW;
END $$;

-- ---------- 3. Corte consistente ----------
-- SHARE choca con el ROW EXCLUSIVE de todo INSERT o UPDATE: espera a que terminen las escrituras en curso y frena las
-- nuevas hasta el fin de la transacción que llama. Al volver, todo lo escrito antes del corte ya está confirmado.
-- SECURITY DEFINER porque LOCK ... IN SHARE MODE exige UPDATE, DELETE o TRUNCATE sobre `cita`, y el extractor no debe
-- tener ninguno: solo recibe permiso de ejecutar esta función, que no hace nada más.
-- Debe llamarse DENTRO de una transacción (BEGIN ... COMMIT): en modo autocommit el bloqueo se soltaría al terminar
-- esta misma sentencia y el corte no protegería las lecturas siguientes.
CREATE FUNCTION extraccion_tomar_corte() RETURNS timestamptz
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public
AS $$
BEGIN
    LOCK TABLE cita IN SHARE MODE;
    RETURN clock_timestamp();
END $$;

REVOKE ALL ON FUNCTION extraccion_tomar_corte() FROM PUBLIC;

-- ---------- 4. Rol de extracción ----------
-- Igual que en 011: se crea sin poder iniciar sesión; aplicar.sh lo habilita con EXTRACTOR_DB_PASSWORD del .env.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_extractor') THEN
        CREATE ROLE app_extractor NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
END $$;

-- Mientras el extractor ESPERA la pausa, las reservas nuevas hacen fila detrás de él, y los servicios abandonan una espera
-- a los 5 s (lock_timeout de medicitas_comun/app.py). Con 2 s, si una transacción larga demora la pausa, el extractor
-- desiste antes que las reservas (falla con 55P03 y Airflow reintenta) y deja unos 3 s para la lectura en sí.
-- Va en el rol, no en el código: aplica a toda sesión del extractor, y nadie puede olvidarlo.
ALTER ROLE app_extractor SET lock_timeout = '2s';

GRANT EXECUTE ON FUNCTION extraccion_tomar_corte() TO app_extractor;

-- SELECT por columna: lo que el lote necesita (docs/etapa2/01-contrato-lote-crudo.md) y nada más. Sin acceso a
-- paciente, nota_clinica, registro_auditoria, ni a paciente_id, motivo_cancelacion, creada_por o cancelada_por de cita:
-- la capa analítica no puede copiar lo que la cuenta que la alimenta no puede leer (E2-10).
GRANT SELECT (id, clinica_id, profesional_id, servicio_id, estado, inicio, fin, creada_en,
              cancelada_en, cita_origen_id, version, actualizada_en) ON cita TO app_extractor;
GRANT SELECT (id, nombre, identificador, zona_horaria)                 ON clinica      TO app_extractor;
GRANT SELECT (id, clinica_id, usuario_id, especialidad_id, activo)     ON profesional  TO app_extractor;
GRANT SELECT (id, nombre)                                              ON usuario      TO app_extractor;
GRANT SELECT (id, clinica_id, nombre, duracion_minutos, especialidad_id, activo) ON servicio TO app_extractor;
GRANT SELECT (id, nombre)                                              ON especialidad TO app_extractor;
