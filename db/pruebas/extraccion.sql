-- Prueba de la migración 012 (Etapa 2, E2-1, E2-10) contra un PostgreSQL real. Arma su propia clínica y lo deshace
-- todo al final (ROLLBACK), así que se puede correr sobre la base con la semilla:
--
--   docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/pruebas/extraccion.sql
--
-- Comprueba lo que el motor garantiza: la versión y la marca de actualización, que las reglas de 007 siguen intactas, y
-- qué puede y qué no puede leer el extractor. La espera de una reserva durante la pausa necesita dos sesiones a la vez:
-- la prueba el extractor (CA4), no este archivo.

\set ON_ERROR_STOP 1
BEGIN;

-- ---------- Datos mínimos: una clínica con un profesional, un servicio, un paciente y un usuario ----------
INSERT INTO clinica (id, nombre, identificador, zona_horaria) VALUES
    ('00000000-0000-0000-0000-0000000e000a', 'Clínica E', 'prueba-extraccion', 'America/Costa_Rica');
INSERT INTO especialidad (id, clinica_id, nombre) VALUES
    ('00000000-0000-0000-0000-0000000e00a1', '00000000-0000-0000-0000-0000000e000a', 'General');
INSERT INTO usuario (id, clinica_id, rol_id, keycloak_sub, nombre) VALUES
    ('00000000-0000-0000-0000-0000000e0a01', '00000000-0000-0000-0000-0000000e000a', 3, 'sub-e-rec', 'Recepción E'),
    ('00000000-0000-0000-0000-0000000e0a02', '00000000-0000-0000-0000-0000000e000a', 4, 'sub-e-pro', 'Profesional E');
INSERT INTO profesional (id, clinica_id, usuario_id, especialidad_id, numero_colegiado) VALUES
    ('00000000-0000-0000-0000-0000000eaa01', '00000000-0000-0000-0000-0000000e000a',
     '00000000-0000-0000-0000-0000000e0a02', '00000000-0000-0000-0000-0000000e00a1', 'COL-E');
INSERT INTO servicio (id, clinica_id, nombre, duracion_minutos, especialidad_id) VALUES
    ('00000000-0000-0000-0000-0000000e05a1', '00000000-0000-0000-0000-0000000e000a', 'Consulta', 30,
     '00000000-0000-0000-0000-0000000e00a1');
INSERT INTO profesional_servicio (clinica_id, profesional_id, servicio_id) VALUES
    ('00000000-0000-0000-0000-0000000e000a', '00000000-0000-0000-0000-0000000eaa01', '00000000-0000-0000-0000-0000000e05a1');
INSERT INTO paciente (id, clinica_id, identificacion, nombre, fecha_nacimiento) VALUES
    ('00000000-0000-0000-0000-0000000e00f1', '00000000-0000-0000-0000-0000000e000a', '1-0000-0001', 'Paciente E', '1990-01-01');

-- now() queda fijo al inicio de esta transacción; la pausa garantiza que clock_timestamp() ya sea posterior.
SELECT pg_sleep(0.01);

-- Dos citas reservadas: E1 se cancela y E2 se usa para intentar fijar la versión a mano.
INSERT INTO cita (id, clinica_id, paciente_id, profesional_id, servicio_id, inicio, fin, creada_por)
SELECT ('00000000-0000-0000-0000-0000000ec00' || n)::uuid, '00000000-0000-0000-0000-0000000e000a',
       '00000000-0000-0000-0000-0000000e00f1', '00000000-0000-0000-0000-0000000eaa01',
       '00000000-0000-0000-0000-0000000e05a1',
       timestamptz '2030-01-07 15:00Z' + n * interval '1 hour',
       timestamptz '2030-01-07 15:30Z' + n * interval '1 hour',
       '00000000-0000-0000-0000-0000000e0a01'
  FROM generate_series(1, 2) AS n;

DO $$
DECLARE
    v   integer;
    a1  timestamptz;
    a2  timestamptz;
BEGIN
    -- ===== Una cita nueva nace con versión 1 y la hora real de escritura =====
    SELECT version, actualizada_en INTO v, a1 FROM cita WHERE id = '00000000-0000-0000-0000-0000000ec001';
    IF v <> 1 THEN RAISE EXCEPTION 'FALLA cita nueva: versión % en vez de 1', v; END IF;
    -- Si el valor por defecto fuera now(), sería igual al inicio de la transacción, no posterior.
    IF a1 <= now() THEN RAISE EXCEPTION 'FALLA cita nueva: actualizada_en usa now(), no clock_timestamp()'; END IF;
    RAISE NOTICE 'OK    cita nueva: versión 1 y actualizada_en posterior al inicio de la transacción';

    -- ===== Cancelar sube la versión y la marca, en la misma transacción =====
    UPDATE cita SET estado = 'CANCELADA', cancelada_por = '00000000-0000-0000-0000-0000000e0a01',
                    cancelada_en = now(), motivo_cancelacion = 'prueba'
     WHERE id = '00000000-0000-0000-0000-0000000ec001';
    SELECT version, actualizada_en INTO v, a2 FROM cita WHERE id = '00000000-0000-0000-0000-0000000ec001';
    IF v <> 2 THEN RAISE EXCEPTION 'FALLA cancelar: versión % en vez de 2', v; END IF;
    IF a2 <= a1 THEN RAISE EXCEPTION 'FALLA cancelar: actualizada_en no avanzó (% -> %)', a1, a2; END IF;
    RAISE NOTICE 'OK    cancelar: versión 2 y actualizada_en avanza';

    -- ===== La versión no se fija a mano: la asigna el trigger =====
    UPDATE cita SET version = 99, actualizada_en = '2000-01-01' WHERE id = '00000000-0000-0000-0000-0000000ec002';
    SELECT version, actualizada_en INTO v, a2 FROM cita WHERE id = '00000000-0000-0000-0000-0000000ec002';
    IF v <> 2 OR a2 < now() THEN RAISE EXCEPTION 'FALLA versión a mano: quedó versión % y marca %', v, a2; END IF;
    RAISE NOTICE 'OK    versión a mano: el trigger la ignora (queda 2, no 99)';

    -- ===== Las reglas de 007 siguen intactas (regresión) =====
    BEGIN
        UPDATE cita SET estado = 'RESERVADA' WHERE id = '00000000-0000-0000-0000-0000000ec001';
        RAISE EXCEPTION 'FALLA 007: una cita CANCELADA admitió un cambio';
    EXCEPTION WHEN check_violation THEN
        RAISE NOTICE 'OK    007: un estado final sigue sin admitir cambios';
    END;
    BEGIN
        UPDATE cita SET inicio = inicio + interval '1 day' WHERE id = '00000000-0000-0000-0000-0000000ec002';
        RAISE EXCEPTION 'FALLA 007: se editó el inicio de una cita';
    EXCEPTION WHEN check_violation THEN
        RAISE NOTICE 'OK    007: los datos de una cita siguen sin editarse';
    END;

    -- ===== Ninguna cita quedó sin marca (el relleno de las existentes) =====
    IF EXISTS (SELECT 1 FROM cita WHERE actualizada_en IS NULL OR version < 1) THEN
        RAISE EXCEPTION 'FALLA relleno: hay citas sin actualizada_en o con versión inválida';
    END IF;
    RAISE NOTICE 'OK    relleno: todas las citas tienen versión y marca';

    -- ===== Lo que el extractor puede leer (y nada más) =====
    IF NOT has_column_privilege('app_extractor', 'cita', 'version', 'SELECT')
       OR NOT has_column_privilege('app_extractor', 'cita', 'actualizada_en', 'SELECT')
       OR NOT has_column_privilege('app_extractor', 'usuario', 'nombre', 'SELECT') THEN
        RAISE EXCEPTION 'FALLA extractor: no puede leer una columna que el lote necesita';
    END IF;
    IF has_column_privilege('app_extractor', 'cita', 'paciente_id', 'SELECT')
       OR has_column_privilege('app_extractor', 'cita', 'motivo_cancelacion', 'SELECT')
       OR has_column_privilege('app_extractor', 'cita', 'creada_por', 'SELECT')
       OR has_column_privilege('app_extractor', 'cita', 'cancelada_por', 'SELECT')
       OR has_table_privilege('app_extractor', 'paciente', 'SELECT')
       OR has_table_privilege('app_extractor', 'nota_clinica', 'SELECT')
       OR has_table_privilege('app_extractor', 'registro_auditoria', 'SELECT') THEN
        RAISE EXCEPTION 'FALLA extractor: puede leer datos de pacientes, notas o bitácora (E2-10)';
    END IF;
    IF has_table_privilege('app_extractor', 'cita', 'INSERT, UPDATE, DELETE, TRUNCATE') THEN
        RAISE EXCEPTION 'FALLA extractor: puede escribir en cita';
    END IF;
    RAISE NOTICE 'OK    extractor: lee solo las columnas del lote, sin pacientes, notas ni bitácora, y no escribe';

    IF NOT EXISTS (SELECT 1 FROM pg_db_role_setting
                    WHERE setrole = 'app_extractor'::regrole AND 'lock_timeout=2s' = ANY (setconfig)) THEN
        RAISE EXCEPTION 'FALLA extractor: no tiene su propio lock_timeout de 2 s';
    END IF;
    RAISE NOTICE 'OK    extractor: lock_timeout propio de 2 s';
END $$;

-- ===== El extractor toma el corte, y la pausa dura hasta el fin de SU transacción =====
SET ROLE app_extractor;
SELECT extraccion_tomar_corte() IS NOT NULL AS corte_tomado \gset
SELECT count(*) FROM cita WHERE clinica_id = '00000000-0000-0000-0000-0000000e000a' \gset leidas_
RESET ROLE;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_locks
                    WHERE locktype = 'relation' AND relation = 'cita'::regclass
                      AND pid = pg_backend_pid() AND mode = 'ShareLock' AND granted) THEN
        RAISE EXCEPTION 'FALLA corte: después de la función, la transacción ya no tiene la pausa (ShareLock)';
    END IF;
    RAISE NOTICE 'OK    corte: la función deja la pausa tomada hasta el fin de la transacción';
END $$;

\if :corte_tomado
\else
    \echo 'FALLA corte: el extractor no pudo tomar el corte'
    SELECT 1/0;
\endif

SELECT :leidas_count = 2 AS leidas_ok \gset
\if :leidas_ok
    \echo 'OK    extractor: lee las citas de la clínica (2)'
\else
    \echo 'FALLA extractor: no leyó las 2 citas de prueba'
    SELECT 1/0;
\endif

\echo '--- la migración 012 respondió como se esperaba ---'
ROLLBACK;
