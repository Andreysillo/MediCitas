#!/bin/sh
# Prepara db-analitica, el PostgreSQL de METADATOS de la Etapa 2 (no guarda datos de negocio: esos viven en Parquet).
#
# Lo corre el servicio `preparar-analitica` en cada `docker compose up`, igual que aplicar.sh en el OLTP. Por cada
# herramienta crea, si no existen, un rol y una base con el mismo nombre, y fija la contraseña del .env. Es idempotente:
# correrlo de nuevo no cambia nada, y agregar una herramienta es agregar una línea al final.
#
# Cada herramienta solo entra a SU base: se le quita a PUBLIC el permiso de conectarse, así la cuenta de Airflow no
# puede abrir la base de Superset ni la del metastore.

set -eu

preparar() {
    nombre="$1"
    clave="$2"
    [ -n "$clave" ] || { echo "falta la contraseña de la base $nombre en .env" >&2; exit 1; }
    # La contraseña viaja como variable de psql (:'clave'), que la escapa: no se concatena en el SQL.
    psql -v ON_ERROR_STOP=1 -q -v nombre="$nombre" -v clave="$clave" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN', :'nombre')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'nombre') \gexec
ALTER ROLE :"nombre" PASSWORD :'clave';
SELECT format('CREATE DATABASE %I OWNER %I', :'nombre', :'nombre')
 WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'nombre') \gexec
REVOKE ALL ON DATABASE :"nombre" FROM PUBLIC;
SQL
    echo "lista: base $nombre"
}

preparar airflow "${AIRFLOW_DB_PASSWORD:-}"
preparar metastore "${METASTORE_DB_PASSWORD:-}"
preparar superset "${SUPERSET_DB_PASSWORD:-}"
