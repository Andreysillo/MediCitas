"""Configuración de Superset (docs/etapa2/09-entorno.md y 10-superset.md). Los secretos vienen del entorno (.env),
nunca del repositorio."""

import os
from urllib.parse import quote

SECRET_KEY = os.environ["SUPERSET_SECRET_KEY"]

# Metadatos de Superset (usuarios, gráficos, dashboards) en su propia base de db-analitica.
SQLALCHEMY_DATABASE_URI = (
    f"postgresql+psycopg2://superset:{quote(os.environ['SUPERSET_DB_PASSWORD'], safe='')}@db-analitica:5432/superset"
)

# ---------- Caché (10-superset.md, sección 5) ----------
# En archivos dentro del contenedor: sin servicio aparte. Reiniciar Superset la vacía, lo que nunca da un resultado
# viejo. Los resultados vencen a los 10 minutos como red de seguridad; lo normal es que el DAG los invalide al publicar.
CACHE_SEGUNDOS = 600

# UN SOLO almacén para los resultados de los gráficos (DATA_CACHE_CONFIG) y la caché general (CACHE_CONFIG). La API de
# invalidación de Superset 4.1 (superset/cachekeys/api.py) borra las llaves de la caché GENERAL, aunque los resultados
# se guarden en la de datos: con dos almacenes separados, invalidar no borraría ningún resultado.
_CACHE = {"CACHE_TYPE": "FileSystemCache", "CACHE_DIR": "/app/superset_home/cache",
          "CACHE_DEFAULT_TIMEOUT": CACHE_SEGUNDOS, "CACHE_KEY_PREFIX": "medicitas_"}
DATA_CACHE_CONFIG = _CACHE
CACHE_CONFIG = _CACHE
# Superset anota cada llave de caché en su base: así la API /api/v1/cachekey/invalidate puede borrar todas las de un
# dataset. Sin esto, invalidar no tendría qué borrar.
STORE_CACHE_KEYS_IN_METADATA_DB = True

# ---------- Seguridad (10-superset.md, sección 4) ----------
FEATURE_FLAGS = {
    # Cada dashboard declara qué roles lo ven: una cuenta de clínica no abre otro dashboard aunque adivine su id.
    "DASHBOARD_RBAC": True,
}
AUTH_USER_REGISTRATION = False   # las cuentas las crea seguridad.py, nadie se registra solo
PUBLIC_ROLE_LIKE = None          # sin sesión no se ve nada
