"""La tarea invalidar_cache nombra los datasets EXACTAMENTE como están en la exportación de Superset.

Superset responde 201 aunque no encuentre ningún dataset con ese nombre, catálogo y esquema: un error de tipeo dejaría
la caché sin invalidar, en silencio. Esta prueba lo atrapa sin levantar Superset.
"""

from pathlib import Path

import yaml

import cache_superset

EXPORTACION = Path(__file__).resolve().parents[2] / "superset" / "exportacion"


def _yaml(carpeta):
    return [
        yaml.safe_load(p.read_text(encoding="utf-8"))
        for p in (EXPORTACION / carpeta).rglob("*.yaml")
    ]


def test_invalida_todos_los_datasets_exportados_con_su_base_catalogo_y_esquema():
    bases = {b["uuid"]: b["database_name"] for b in _yaml("databases")}
    exportados = {
        (bases[d["database_uuid"]], d.get("catalog"), d["schema"], d["table_name"])
        for d in _yaml("datasets")
    }
    pedidos = {
        (ds["database_name"], ds["catalog"], ds["schema"], ds["datasource_name"])
        for ds in cache_superset.cuerpo()["datasources"]
    }
    assert pedidos == exportados
