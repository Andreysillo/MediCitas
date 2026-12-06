"""Los comandos que llama el DAG (06-dag.md, sección 4):

    python -m etl recuperar
    python -m etl transformar --pendientes | --lotes "L1,L2"
    python -m etl validar  --lotes "L1,L2"
    python -m etl publicar --lotes "L1,L2"

Y uno a mano, que no es del DAG:

    python -m etl registrar        crea en el metastore las tablas y particiones que falten

La última línea de stdout es el resultado en JSON, en una sola línea. Una falla termina con código distinto de 0.
"""

import argparse
import json
import os
import sys
from pathlib import Path

from etl import catalogo, control, rutas
from etl.lotes import listos
from etl.publicacion import publicar, recuperar
from etl.sesion import crear_sesion
from etl.transformar import transformar
from etl.validacion import validar


def _argumentos(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m etl")
    fases = parser.add_subparsers(dest="fase", required=True)
    fases.add_parser("recuperar")
    fases.add_parser("registrar")
    for fase in ("transformar", "validar", "publicar"):
        cuales = fases.add_parser(fase).add_mutually_exclusive_group(required=True)
        cuales.add_argument(
            "--lotes", type=lambda texto: [lote for lote in texto.split(",") if lote]
        )
        if fase == "transformar":
            cuales.add_argument("--pendientes", action="store_true")
    return parser.parse_args(argv)


def ejecutar(argv: list[str] | None = None) -> dict:
    args = _argumentos(argv)
    data_root = Path(os.getenv("DATA_ROOT", "/data"))
    dag_run_id = os.getenv("AIRFLOW_CTX_DAG_RUN_ID")  # la pone Airflow en las tareas

    # Sin nada que hacer no se arranca Spark: el DAG corre cada hora y cada sesión cuesta segundos y 1 GB de memoria.
    if args.fase == "recuperar" and not rutas.diario(data_root).exists():
        return {"estado": "OK", "accion": "NADA"}
    if getattr(args, "lotes", None) == []:
        return {
            "transformar": lambda: transformar(None, data_root, []).resumen,
            "validar": lambda: validar(None, data_root, []),
            "publicar": lambda: publicar(None, data_root, [], catalogo.SinCatalogo()),
        }[args.fase]()

    # SPARK_CONF_DIR solo existe donde hay metastore (compose.yml, airflow-scheduler).
    con_catalogo = args.fase in ("recuperar", "publicar", "registrar") and bool(
        os.getenv("SPARK_CONF_DIR")
    )
    spark = crear_sesion(f"medicitas-{args.fase}", hive=con_catalogo)
    try:
        if args.fase == "transformar":
            lotes = args.lotes
            if args.pendientes:
                aplicados = control.aplicados(spark, data_root)
                lotes = [lote for lote in listos(data_root) if lote not in aplicados]
            return transformar(spark, data_root, lotes).resumen
        if args.fase == "validar":
            return validar(spark, data_root, args.lotes, dag_run_id)
        destino = catalogo.abrir(spark, data_root)
        if args.fase == "registrar":
            return catalogo.registrar(destino)
        if args.fase == "recuperar":
            return recuperar(spark, data_root, destino)
        return publicar(spark, data_root, args.lotes, destino, dag_run_id)
    finally:
        spark.stop()


if __name__ == "__main__":
    resultado = ejecutar()
    print(json.dumps(resultado, ensure_ascii=False))
    sys.stdout.flush()
