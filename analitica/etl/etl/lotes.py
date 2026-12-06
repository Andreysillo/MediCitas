"""Lectura de lotes crudos con la regla del consumidor del contrato 1 (sección 4).

El ETL solo acepta como listo un lote que:
- está en `crudo/lotes/` (nunca en `_tmp/`): la ruta se arma aquí, no se recibe;
- tiene `_MANIFEST.json` con `"estado": "LISTO"`, una `esquema_version` conocida y su propio `lote_id`;
- tiene exactamente los cuatro archivos, y sus conteos y SHA-256 en el disco coinciden con el manifiesto.

Si algo no coincide se lanza `LoteNoListo`: el job termina con error y la tarea del DAG queda en rojo. Un lote dañado no
se salta en silencio, porque saltarlo sería perder sus cambios sin rastro.

La verificación de integridad lee los bytes con Python (igual que el extractor al escribirlos); los REGISTROS los lee y
transforma Spark.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.types import StringType, StructField, StructType

from etl.esquemas import ARCHIVOS, ESQUEMAS_CONOCIDOS

PATRON_LOTE = re.compile(r"^L\d{8}T\d{6}Z$")

# Una fila por línea del archivo, sin interpretar: así la cuarentena puede guardar la línea original tal cual.
LINEA = StructType([StructField("lote_id", StringType()), StructField("registro", StringType())])


class LoteNoListo(Exception):
    """El lote no cumple la regla del consumidor: no se aplica y la ejecución falla de forma visible."""


@dataclass
class Lectura:
    manifiestos: dict[str, dict]  # lote_id -> manifiesto verificado
    lineas: dict[str, DataFrame]  # entidad ('cita', 'clinica', ...) -> DataFrame(lote_id, registro)

    def leidos(self, archivo: str = "citas.jsonl") -> dict[str, int]:
        """Registros por lote según el manifiesto ya verificado (son los mismos que hay en el disco)."""
        return {
            lote: next(a["registros"] for a in m["archivos"] if a["nombre"] == archivo)
            for lote, m in self.manifiestos.items()
        }


def carpeta_lotes(data_root: Path) -> Path:
    return Path(data_root) / "crudo" / "lotes"


def listos(data_root: Path) -> list[str]:
    """Los lotes con manifiesto, en orden de corte. Que el contenido coincida lo comprueba `verificar_lote` al leerlos."""
    return sorted(
        m.parent.name
        for m in carpeta_lotes(data_root).glob("L*/_MANIFEST.json")
        if PATRON_LOTE.match(m.parent.name)
    )


def verificar_lote(data_root: Path, lote_id: str) -> dict:
    """Devuelve el manifiesto si el lote está listo; si no, lanza LoteNoListo con la causa."""
    if not PATRON_LOTE.match(lote_id):
        raise LoteNoListo(f"{lote_id!r} no es un identificador de lote (L + yyyyMMddTHHmmssZ)")
    carpeta = carpeta_lotes(data_root) / lote_id
    ruta_manifiesto = carpeta / "_MANIFEST.json"
    if not ruta_manifiesto.is_file():
        raise LoteNoListo(
            f"{lote_id}: no existe {ruta_manifiesto}; sin manifiesto, la carpeta no es un lote"
        )
    try:
        manifiesto = json.loads(ruta_manifiesto.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise LoteNoListo(f"{lote_id}: el manifiesto no es JSON válido ({e})") from e

    if manifiesto.get("lote_id") != lote_id:
        raise LoteNoListo(
            f"{lote_id}: el manifiesto dice ser del lote {manifiesto.get('lote_id')!r}"
        )
    if manifiesto.get("estado") != "LISTO":
        raise LoteNoListo(f"{lote_id}: estado {manifiesto.get('estado')!r}, se esperaba 'LISTO'")
    if manifiesto.get("esquema_version") not in ESQUEMAS_CONOCIDOS:
        raise LoteNoListo(
            f"{lote_id}: esquema_version {manifiesto.get('esquema_version')!r} desconocida; "
            f"este ETL lee {sorted(ESQUEMAS_CONOCIDOS)}"
        )
    if manifiesto.get("tipo") not in ("INICIAL", "INCREMENTAL"):
        raise LoteNoListo(f"{lote_id}: tipo {manifiesto.get('tipo')!r} desconocido")

    nombres = [a.get("nombre") for a in manifiesto.get("archivos", [])]
    if sorted(nombres) != sorted(ARCHIVOS):
        raise LoteNoListo(
            f"{lote_id}: el manifiesto lista {nombres}, se esperaban {list(ARCHIVOS)}"
        )
    for archivo in manifiesto["archivos"]:
        ruta = carpeta / archivo["nombre"]
        if not ruta.is_file():
            raise LoteNoListo(f"{lote_id}: falta {archivo['nombre']}")
        contenido = ruta.read_bytes()
        registros = contenido.count(b"\n")
        sha = hashlib.sha256(contenido).hexdigest()
        if registros != archivo.get("registros") or sha != archivo.get("sha256"):
            raise LoteNoListo(
                f"{lote_id}: {archivo['nombre']} no coincide con el manifiesto "
                f"({registros} registros y sha {sha[:12]} en el disco; el manifiesto dice "
                f"{archivo.get('registros')} y {str(archivo.get('sha256'))[:12]})"
            )
    return manifiesto


def leer_lotes(spark: SparkSession, data_root: Path, lote_ids: list[str]) -> Lectura:
    """Verifica todos los lotes y, solo si todos están listos, los lee: una lectura de Spark por entidad para todos los
    lotes juntos. Cada línea queda como texto en `registro`, con su `lote_id`; la interpreta `calidad`.
    """
    lote_ids = sorted(set(lote_ids))
    manifiestos = {lote: verificar_lote(data_root, lote) for lote in lote_ids}

    lineas = {}
    for archivo, entidad in ARCHIVOS.items():
        if not lote_ids:
            lineas[entidad] = spark.createDataFrame([], LINEA)
            continue
        rutas = [str(carpeta_lotes(data_root) / lote / archivo) for lote in lote_ids]
        lineas[entidad] = (
            spark.read.text(rutas)
            # El lote sale de la ruta de cada archivo: .../lotes/L20261201T153000Z/citas.jsonl
            .select(
                F.regexp_extract(F.input_file_name(), r"/(L\d{8}T\d{6}Z)/[^/]+$", 1).alias(
                    "lote_id"
                ),
                F.col("value").alias("registro"),
            )
        )
    return Lectura(manifiestos, lineas)
