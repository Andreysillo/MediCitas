# Imagen de Airflow de MediCitas: Airflow + Java + PySpark. Las tareas corren Spark en modo local dentro del contenedor
# (docs/etapa2/06-dag.md, sección 6): el enunciado pide Spark local, sin clúster.
#
# El código (DAG, extractor y ETL) no se copia aquí: el compose monta analitica/ en /opt/analitica, de solo lectura.
FROM apache/airflow:2.10.5-python3.12

USER root
# Java: Spark corre sobre la JVM. /data es el volumen compartido: Docker copia el dueño de esta carpeta al volumen cuando
# lo crea vacío, así Airflow (uid 50000) puede escribir en él.
RUN apt-get update \
 && apt-get install -y --no-install-recommends openjdk-17-jre-headless \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /data && chown airflow:root /data
USER airflow

# apache-airflow fijo en la misma versión: así pip no la cambia al instalar lo demás.
# psycopg: la misma versión que el extractor y la Etapa 1. pytest: para las pruebas del DAG (pruebas-dags).
# pyhive: la publicación manda REFRESH TABLE al Spark Thrift Server (05-publicacion-recuperacion.md, paso 8).
# La misma imagen corre el Spark Thrift Server (servicio spark-thrift): PySpark ya trae sus jars.
RUN pip install --no-cache-dir \
    "apache-airflow==2.10.5" \
    "pyspark==3.5.5" \
    "psycopg[binary]==3.3.7" \
    "pyhive[hive_pure_sasl]==0.7.0" \
    "pytest==9.2.0"
