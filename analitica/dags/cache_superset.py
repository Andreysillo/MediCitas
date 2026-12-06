"""Invalida la caché de Superset al terminar de publicar (05-publicacion-recuperacion.md, sección 4; 10-superset.md,
sección 5). Así la siguiente consulta del dashboard lee la carga nueva en vez de un resultado guardado.

Entra con la cuenta `servicio-etl`, que solo puede pedir el token CSRF e invalidar la caché (seguridad.py).
"""

import os

import requests

BASE_DE_DATOS = "Warehouse MediCitas (Spark SQL)"
ESQUEMA = "medicitas_dw"
# Los datasets de la exportación versionada (analitica/superset/exportacion/datasets). Una prueba comprueba que estos
# nombres existen allí: si no coincidieran, la API respondería 201 sin borrar nada.
DATASETS = ("citas_indicadores", "ultima_carga")


def cuerpo() -> dict:
    # Superset busca cada dataset por base, catálogo, esquema y nombre. Con el conector de Hive, el catálogo del dataset
    # es el esquema: sin "catalog", la búsqueda no encuentra nada y la invalidación no borra nada, en silencio.
    return {
        "datasources": [
            {
                "datasource_name": nombre,
                "database_name": BASE_DE_DATOS,
                "catalog": ESQUEMA,
                "schema": ESQUEMA,
                "datasource_type": "table",
            }
            for nombre in DATASETS
        ]
    }


def invalidar() -> str:
    url = os.environ["SUPERSET_URL"]
    s = requests.Session()
    r = s.post(
        f"{url}/api/v1/security/login",
        timeout=30,
        json={
            "username": "servicio-etl",
            "password": os.environ["SUPERSET_ETL_PASSWORD"],
            "provider": "db",
        },
    )
    r.raise_for_status()
    s.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
    r = s.get(f"{url}/api/v1/security/csrf_token/", timeout=30)
    r.raise_for_status()
    s.headers.update({"X-CSRFToken": r.json()["result"], "Referer": url})
    r = s.post(f"{url}/api/v1/cachekey/invalidate", json=cuerpo(), timeout=30)
    r.raise_for_status()
    return f"caché de Superset invalidada: {', '.join(DATASETS)}"
