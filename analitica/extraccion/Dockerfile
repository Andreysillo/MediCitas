# Extractor de la Etapa 2: un programa que corre, produce un lote y termina (no es un servidor).
FROM python:3.12-slim AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

# Primero las dependencias y después el código: si solo cambia el código, Docker reutiliza esta capa.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY extraccion.py .

# ---- Pruebas: `docker compose --profile pruebas run --rm pruebas-extraccion`. Cada prueba usa su propia carpeta
# temporal como DATA_ROOT, así que no tocan el volumen de datos. ----
FROM base AS pruebas
COPY requirements-dev.txt .
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY tests ./tests
USER nobody
CMD ["python", "-m", "pytest", "-p", "no:cacheprovider", "-q"]

# ---- Producción: la última etapa, la que construye `docker compose build` por defecto. ----
FROM base AS produccion
# /data es el volumen compartido. Todo lo que escribe en él corre como uid 50000, el usuario de Airflow, que es quien
# ejecuta el extractor y el ETL en el DAG (docs/etapa2/06-dag.md, sección 6). Docker copia el dueño de esta carpeta al
# volumen cuando lo crea vacío. Sin privilegios: uid 50000 no es root.
RUN mkdir /data && chown 50000:0 /data
USER 50000
CMD ["python", "-m", "extraccion"]
