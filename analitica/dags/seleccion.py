"""Qué lotes aplica una ejecución del DAG, según sus parámetros (docs/etapa2/06-dag.md, sección 3).

Devuelve los argumentos que recibe `python -m etl transformar`. No depende de Airflow ni de Spark: solo mira qué lotes
listos hay en el disco, así se prueba sin levantar nada.
"""

import re
from datetime import date
from pathlib import Path

# El nombre de un lote es L + su corte en UTC (contrato 1): L20261201T153000Z.
PATRON_LOTE = re.compile(r"^L\d{8}T\d{6}Z$")


def lotes_listos(carpeta: Path) -> list[str]:
    """Los lotes de lotes/ que tienen manifiesto, en orden de corte. Sin manifiesto, una carpeta no es un lote."""
    if not carpeta.exists():
        return []
    return sorted(
        p.name
        for p in carpeta.iterdir()
        if PATRON_LOTE.match(p.name) and (p / "_MANIFEST.json").exists()
    )


def _dia_del_corte(lote_id: str) -> date:
    return date(int(lote_id[1:5]), int(lote_id[5:7]), int(lote_id[7:9]))


def argumentos(
    carpeta: Path,
    lotes: list[str] | None = None,
    desde: str | None = None,
    hasta: str | None = None,
) -> str:
    """Los argumentos de `transformar`:
      - sin parámetros: `--pendientes` (los decide el ETL, que sabe cuáles ya aplicó);
      - `lotes`: esos, aunque ya se hayan aplicado (para demostrar que repetir no cambia nada);
      - `desde`/`hasta` (AAAA-MM-DD): los lotes cuyo corte cae en el periodo, ambos días incluidos.
    Un parámetro inválido es un error aquí, antes de que arranque Spark."""
    if lotes and (desde or hasta):
        raise ValueError("se pide una lista de lotes y un periodo a la vez: usar uno solo")
    if lotes:
        faltan = sorted(set(lotes) - set(lotes_listos(carpeta)))
        if faltan:
            raise ValueError(f"lotes inexistentes o sin manifiesto: {', '.join(faltan)}")
        return f'--lotes "{",".join(sorted(set(lotes)))}"'
    if desde or hasta:
        inicio = date.fromisoformat(desde) if desde else date.min
        fin = date.fromisoformat(hasta) if hasta else date.max
        if inicio > fin:
            raise ValueError(f"el periodo empieza ({desde}) después de terminar ({hasta})")
        elegidos = [l for l in lotes_listos(carpeta) if inicio <= _dia_del_corte(l) <= fin]
        return f'--lotes "{",".join(elegidos)}"'
    return "--pendientes"
