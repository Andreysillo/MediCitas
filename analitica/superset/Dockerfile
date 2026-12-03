# Superset de MediCitas (docs/etapa2/09-entorno.md). La imagen oficial viene sin controladores de bases de datos.
FROM apache/superset:4.1.2

USER root
# psycopg2: la base de metadatos de Superset (db-analitica). pyhive con SASL en Python puro: habla con el Spark Thrift
# Server (el protocolo de HiveServer2) sin compilar nada.
RUN pip install --no-cache-dir \
    "psycopg2-binary==2.9.10" \
    "pyhive[hive_pure_sasl]==0.7.0"
USER superset
