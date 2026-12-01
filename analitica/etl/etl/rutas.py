"""Rutas del warehouse en el volumen compartido (contrato 2, sección 1). Todas cuelgan de DATA_ROOT (/data)."""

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


def diario(data_root: Path) -> Path:
    """El diario de una publicación en curso (05-publicacion-recuperacion.md, sección 3)."""
    return Path(data_root) / "control" / "publicacion_en_curso.json"


def tiene_datos(carpeta: Path) -> bool:
    """Una tabla que todavía no se publicó no tiene archivos Parquet: se trata como vacía, no como error."""
    return carpeta.is_dir() and any(carpeta.rglob("*.parquet"))
