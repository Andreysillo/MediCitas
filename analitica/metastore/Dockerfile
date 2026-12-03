# Hive Metastore de MediCitas (docs/etapa2/09-entorno.md): el catálogo del warehouse. Guarda qué tablas hay, con qué
# columnas, en qué carpeta y con qué particiones; los datos siguen en Parquet, en /data/warehouse.
#
# 3.1.3: la versión más nueva de metastore que Spark 3.5 soporta oficialmente.
FROM apache/hive:3.1.3

USER root
# El controlador de Postgres que trae la imagen (9.4) no sabe autenticarse con SCRAM, el método por defecto de
# Postgres 16. Se reemplaza por uno actual.
ADD --chmod=644 https://repo1.maven.org/maven2/org/postgresql/postgresql/42.7.4/postgresql-42.7.4.jar /opt/hive/lib/
# Corre como uid 50000 (el de Airflow), el dueño de /data: el metastore crea las carpetas de las bases y particiones
# nuevas. Hadoop necesita que el uid tenga nombre en /etc/passwd.
RUN rm /opt/hive/lib/postgresql-9.4.1208.jre7.jar \
 && useradd --uid 50000 --gid 0 --no-create-home --home-dir /tmp analitica
COPY --chmod=755 iniciar.sh /iniciar.sh
COPY hive-site.xml /opt/hive/conf/hive-site.xml
USER 50000
ENTRYPOINT ["/iniciar.sh"]
