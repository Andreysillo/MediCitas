#!/bin/bash
# Arranque del metastore. El de la imagen crea el esquema SIEMPRE y falla si ya existe, así que un reinicio lo tumbaría.
# Este lo crea solo la primera vez: si `schematool -info` ya lo encuentra, sigue de largo.
set -eu

export HIVE_CONF_DIR=/opt/hive/conf
# Memoria de la JVM: el catálogo es pequeño (unas pocas tablas y particiones).
export HADOOP_CLIENT_OPTS="-Xmx256m"

if ! schematool -dbType postgres -info >/dev/null 2>&1; then
    schematool -dbType postgres -initSchema
fi

exec hive --skiphadoopversion --skiphbasecp --service metastore
