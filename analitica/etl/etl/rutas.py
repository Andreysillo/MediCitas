"""Rutas del warehouse en el volumen compartido (contrato 2, sección 1). Todas cuelgan de DATA_ROOT (/data)."""

import json
import os
from pathlib import Path

BASE_DE_DATOS = "medicitas_dw"


def warehouse(data_root: Path) -> Path:
    return Path(data_root) / "warehouse" / f"{BASE_DE_DATOS}.db"


def tabla(data_root: Path, nombre: str) -> Path:
    """La carpeta visible de una tabla: lo que leen el Thrift Server y Superset."""
    return warehouse(data_root) / nombre


def staging_raiz(data_root: Path) -> Path:
    """Lo preparado y aún no visible. Fuera del catálogo: ninguna consulta lo ve."""
    return Path(data_root) / "warehouse" / "_staging"


def staging(data_root: Path, staging_id: str) -> Path:
    return staging_raiz(data_root) / staging_id


def respaldo_raiz(data_root: Path) -> Path:
    """Lo que una publicación en curso reemplazó, para revertirla. En el mismo volumen que las tablas: un `rename` entre
    carpetas solo es atómico dentro de un mismo sistema de archivos."""
    return Path(data_root) / "warehouse" / "_respaldo"


def diario(data_root: Path) -> Path:
    """El diario de una publicación en curso (05-publicacion-recuperacion.md, sección 3)."""
    return Path(data_root) / "control" / "publicacion_en_curso.json"


def tiene_datos(carpeta: Path) -> bool:
    """Una tabla que todavía no se publicó no tiene archivos Parquet: se trata como vacía, no como error."""
    return carpeta.is_dir() and any(carpeta.rglob("*.parquet"))


def escribir_json(ruta: Path, datos: dict) -> None:
    """Con archivo temporal, fsync y renombrado: se lee el JSON anterior o el nuevo, nunca uno a medias."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    temporal = ruta.with_name(ruta.name + ".tmp")
    with temporal.open("w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporal, ruta)


def leer_json(ruta: Path) -> dict:
    return json.loads(ruta.read_text(encoding="utf-8"))
