"""Configuración de Superset (docs/etapa2/09-entorno.md). Los secretos vienen del entorno (.env), nunca del repositorio.

Lo de seguridad del dashboard (roles por clínica, RLS, sin SQL Lab) y la caché se agregan con la pieza de Superset."""

import os
from urllib.parse import quote

SECRET_KEY = os.environ["SUPERSET_SECRET_KEY"]

# Metadatos de Superset (usuarios, gráficos, dashboards) en su propia base de db-analitica.
SQLALCHEMY_DATABASE_URI = (
    f"postgresql+psycopg2://superset:{quote(os.environ['SUPERSET_DB_PASSWORD'], safe='')}@db-analitica:5432/superset"
)
