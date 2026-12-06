"""Experimento de optimización medida (E2-12). Informe: docs/etapa2/13-optimizacion.md.

Qué se compara: la fase `transformar` del ETL en dos variantes, con los mismos datos, la misma máquina y la misma
configuración de Spark que el DAG (spark-defaults.conf: driver de 768 MB, modo local):

    dos_lecturas   la versión inicial: las citas válidas y las rechazadas salen del mismo DataFrame sin materializar, así
                   que Spark lee e interpreta el archivo de citas del lote dos veces
    una_lectura    la optimizada: el resultado de la validación se materializa una vez (transformar.MATERIALIZAR_CITAS)

Sobre el conjunto de rendimiento (analitica/rendimiento, 300 000 citas, semilla 2026), en dos escenarios:

    carga_inicial  el primer lote (228 925 líneas) sobre un warehouse vacío
    incremental    el segundo lote (29 893 líneas) sobre el warehouse con el primero ya publicado

Cada corrida es un proceso nuevo, como cada tarea del DAG: la JVM arranca en frío. Antes de medir se descarta una corrida
de calentamiento por variante (deja los archivos en el caché del sistema operativo, igual para las dos); después se
alternan las variantes, para que una deriva de la máquina no favorezca a una. De cada corrida se guardan el tiempo, las
métricas de Spark (tiempo de CPU de las tareas, bytes leídos, trabajos) y una huella de TODO lo que dejó en el staging:
si las dos variantes no producen exactamente lo mismo, el experimento falla.

Uso (todo en un contenedor desechable; no toca los volúmenes de la pila ni necesita que esté encendida). `--entrypoint
python` salta la entrada de la imagen de Airflow, que esperaría a su base de datos:

    docker compose run --rm --entrypoint python -v ./docs/etapa2/experimento:/resultados pruebas-rendimiento \\
        /opt/analitica/experimento/medir.py --salida /resultados
"""

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

AQUI = Path(__file__).resolve()
GENERADOR = AQUI.parents[1] / "rendimiento" / "generar_rendimiento.py"
CONF_SPARK = AQUI.parents[1] / "spark"  # la misma configuración que los jobs del DAG
VARIANTES = {"dos_lecturas": False, "una_lectura": True}
ESCENARIOS = {"carga_inicial": 0, "incremental": 1}  # el índice del lote que se transforma
VOLATILES = {"detectado_en", "cargado_en"}  # la hora de la corrida: no forma parte del resultado


# ---------------------------------------------------------------- una corrida (proceso hijo)


def _huella(spark, staging: Path) -> dict:
    """Por tabla del staging: filas y una suma de hashes de cada fila, sin las columnas que guardan la hora de la
    corrida. Dos staging con la misma huella tienen las mismas filas (salvo una colisión de 64 bits).
    """
    from pyspark.sql import functions as F

    huella = {}
    for tabla in sorted(p for p in staging.iterdir() if p.is_dir()):
        df = spark.read.parquet(str(tabla))
        columnas = sorted(c for c in df.columns if c not in VOLATILES)
        fila = df.agg(F.count(F.lit(1)), F.sum(F.xxhash64(*columnas))).first()
        huella[tabla.name] = [fila[0], fila[1]]
    metricas = json.loads((staging / "metricas.json").read_text(encoding="utf-8"))
    huella["metricas.json"] = {
        k: v for k, v in metricas.items() if k not in ("iniciado_en", "staging")
    }
    return huella


def _metricas_spark(spark, lineas_de_citas: int) -> dict:
    """De la API de la interfaz de Spark: lo que hicieron las tareas, sumado. Una lectura completa del archivo de citas es
    una etapa que lee sus líneas, más a lo sumo las de los otros archivos del lote, que son de unas decenas. Las lecturas
    del hecho ya publicado (el escenario incremental) tienen otro número de filas y no cuentan."""
    base = f"{spark.sparkContext.uiWebUrl}/api/v1/applications/{spark.sparkContext.applicationId}"
    etapas = json.load(urllib.request.urlopen(f"{base}/stages"))
    trabajos = json.load(urllib.request.urlopen(f"{base}/jobs"))
    lecturas = [e for e in etapas if lineas_de_citas <= e["inputRecords"] < lineas_de_citas + 1000]
    return {
        "cpu_tareas_s": round(sum(e["executorRunTime"] for e in etapas) / 1000, 1),
        "lecturas_citas": len(lecturas),
        "cpu_lecturas_citas_s": round(sum(e["executorRunTime"] for e in lecturas) / 1000, 1),
        "shuffle_mb": round(sum(e["shuffleWriteBytes"] for e in etapas) / 1e6, 1),
        "etapas": len(etapas),
        "trabajos": len(trabajos),
    }


def una_corrida(raiz: Path, lote: str, variante: str) -> dict:
    from etl import transformar as T
    from etl.sesion import crear_sesion

    T.MATERIALIZAR_CITAS = VARIANTES[variante]
    spark = crear_sesion("e2-12")
    inicio = time.perf_counter()
    resumen = T.transformar(spark, raiz, [lote]).resumen
    segundos = time.perf_counter() - inicio
    resultado = {
        "segundos": round(segundos, 2),
        **_metricas_spark(spark, resumen["leidos"]),
        "leidos": resumen["leidos"],
        "huella": _huella(spark, Path(resumen["staging"])),
    }
    spark.stop()
    return resultado


def preparar_incremental(raiz: Path, lote: str) -> None:
    """El warehouse del escenario incremental: el primer lote publicado (con la versión optimizada; da lo mismo)."""
    from etl.catalogo import SinCatalogo
    from etl.publicacion import publicar
    from etl.sesion import crear_sesion
    from etl.transformar import transformar
    from etl.validacion import validar

    spark = crear_sesion("e2-12-preparar")
    transformar(spark, raiz, [lote])
    validar(spark, raiz, [lote])
    publicar(spark, raiz, [lote], SinCatalogo())
    spark.stop()


# ---------------------------------------------------------------- el experimento (proceso principal)


def _hijo(*argumentos: str) -> dict | None:
    entorno = {**os.environ, "SPARK_CONF_DIR": str(CONF_SPARK), "SPARK_UI": "true"}
    r = subprocess.run(
        [sys.executable, str(AQUI), *argumentos], env=entorno, capture_output=True, text=True
    )
    if r.returncode != 0:
        sys.exit(f"falló {' '.join(argumentos)}:\n{r.stderr[-3000:]}")
    lineas = r.stdout.strip().splitlines()
    return json.loads(lineas[-1]) if lineas else None


def _resumen(valores: list[float]) -> dict:
    return {
        "mediana": round(statistics.median(valores), 2),
        "min": min(valores),
        "max": max(valores),
        "dispersion_pct": round(
            100 * (max(valores) - min(valores)) / statistics.median(valores), 1
        ),
    }


def _prueba_de_signos(a_favor: int, pares: int) -> float:
    """Prueba de signos exacta, a una cola: la probabilidad de que la variante optimizada gane en `a_favor` pares o más
    si en realidad las dos fueran iguales (cada par, una moneda al aire)."""
    from math import comb

    return round(sum(comb(pares, k) for k in range(a_favor, pares + 1)) / 2**pares, 3)


def experimento(args) -> int:
    base = args.trabajo
    datos = base / "datos"
    if not (datos / "crudo" / "lotes").exists():
        print(
            f"generando el conjunto de rendimiento ({args.citas} citas, semilla {args.semilla})...",
            flush=True,
        )
        subprocess.run(
            [
                sys.executable,
                str(GENERADOR),
                "--destino",
                str(datos),
                "--citas",
                str(args.citas),
                "--semilla",
                str(args.semilla),
            ],
            check=True,
            capture_output=True,
        )
    lotes = sorted(p.name for p in (datos / "crudo" / "lotes").iterdir() if p.name.startswith("L"))

    corridas = []
    for escenario, indice in ESCENARIOS.items():
        raiz = base / escenario
        shutil.rmtree(raiz, ignore_errors=True)
        for lote in lotes[: indice + 1]:
            shutil.copytree(datos / "crudo" / "lotes" / lote, raiz / "crudo" / "lotes" / lote)
        if escenario == "incremental":
            _hijo("--preparar", str(raiz), lotes[0])

        lote = lotes[indice]
        orden = [("calentamiento", v) for v in VARIANTES]
        for i in range(args.repeticiones):
            variantes = list(VARIANTES) if i % 2 == 0 else list(reversed(VARIANTES))
            orden += [(i + 1, v) for v in variantes]
        for repeticion, variante in orden:
            r = _hijo("--una", str(raiz), lote, variante)
            r |= {
                "escenario": escenario,
                "variante": variante,
                "repeticion": repeticion,
                "lote": lote,
            }
            corridas.append(r)
            print(
                f"{escenario:14} {variante:13} {str(repeticion):13} {r['segundos']:7.2f} s  "
                f"cpu {r['cpu_tareas_s']:6.1f} s  lecturas de citas {r['lecturas_citas']}",
                flush=True,
            )

    # Equivalencia: todas las corridas de un escenario dejan exactamente el mismo staging.
    equivalentes = {}
    for escenario in ESCENARIOS:
        huellas = {
            json.dumps(c["huella"], sort_keys=True) for c in corridas if c["escenario"] == escenario
        }
        equivalentes[escenario] = len(huellas) == 1

    resumen = {}
    for escenario in ESCENARIOS:
        resumen[escenario] = {}
        for variante in VARIANTES:
            medidas = [
                c
                for c in corridas
                if c["escenario"] == escenario
                and c["variante"] == variante
                and c["repeticion"] != "calentamiento"
            ]
            resumen[escenario][variante] = {
                campo: _resumen([c[campo] for c in medidas])
                for campo in ("segundos", "cpu_tareas_s", "cpu_lecturas_citas_s")
            }
            resumen[escenario][variante]["lecturas_citas"] = sorted(
                {c["lecturas_citas"] for c in medidas}
            )
        for campo in ("segundos", "cpu_tareas_s"):
            a, b = (resumen[escenario][v][campo]["mediana"] for v in VARIANTES)
            resumen[escenario][f"mejora_{campo}_pct"] = round(100 * (a - b) / a, 1)
        # ¿La diferencia es de la variante o del ruido? Cada repetición es un par (las dos variantes, una tras otra), así
        # que una deriva de la máquina afecta a las dos por igual: se compara dentro de cada par.
        pares = []
        for i in range(1, args.repeticiones + 1):
            a, b = (
                next(
                    c["segundos"]
                    for c in corridas
                    if c["escenario"] == escenario and c["variante"] == v and c["repeticion"] == i
                )
                for v in VARIANTES
            )
            pares.append(round(100 * (a - b) / a, 1))
        resumen[escenario]["mejora_por_par_pct"] = pares
        resumen[escenario]["pares_a_favor"] = f"{sum(p > 0 for p in pares)} de {len(pares)}"
        resumen[escenario]["p_valor_signos"] = _prueba_de_signos(
            sum(p > 0 for p in pares), len(pares)
        )

    salida = {
        "fecha": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "parametros": {
            "citas": args.citas,
            "semilla": args.semilla,
            "repeticiones": args.repeticiones,
        },
        "entorno": {
            "cpus": os.cpu_count(),
            "python": platform.python_version(),
            "spark_conf": (CONF_SPARK / "spark-defaults.conf")
            .read_text(encoding="utf-8")
            .split("spark.driver.memory")[1]
            .split()[0],
        },
        "equivalentes": equivalentes,
        "resumen": resumen,
        "corridas": [
            {k: v for k, v in c.items() if k != "huella"} | {"huella": c["huella"]}
            for c in corridas
        ],
    }
    if args.salida:
        args.salida.mkdir(parents=True, exist_ok=True)
        (args.salida / "resultados.json").write_text(
            json.dumps(salida, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    print(
        json.dumps({"equivalentes": equivalentes, "resumen": resumen}, ensure_ascii=False, indent=2)
    )
    return 0 if all(equivalentes.values()) else 1


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--citas", type=int, default=300_000)
    p.add_argument("--semilla", type=int, default=2026)
    p.add_argument("--repeticiones", type=int, default=3)
    p.add_argument(
        "--trabajo",
        type=Path,
        default=Path("/tmp/e2_12"),
        help="carpeta de trabajo (se puede borrar)",
    )
    p.add_argument("--salida", type=Path, help="dónde guardar resultados.json")
    p.add_argument("--una", nargs=3, metavar=("RAIZ", "LOTE", "VARIANTE"), help=argparse.SUPPRESS)
    p.add_argument("--preparar", nargs=2, metavar=("RAIZ", "LOTE"), help=argparse.SUPPRESS)
    args = p.parse_args()
    if args.una:
        print(json.dumps(una_corrida(Path(args.una[0]), args.una[1], args.una[2])))
        return 0
    if args.preparar:
        preparar_incremental(Path(args.preparar[0]), args.preparar[1])
        return 0
    return experimento(args)


if __name__ == "__main__":
    sys.exit(main())
