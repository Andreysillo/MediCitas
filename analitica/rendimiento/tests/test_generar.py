"""Pruebas del generador de rendimiento (§4 del enunciado): determinista, con la forma del contrato 1, con los casos que
el ETL tiene que resolver, y aceptado por el ETL real de Persona B sin rechazos."""

import json
from collections import Counter, defaultdict
from datetime import date, datetime

import pytest

import extraccion
import generar_rendimiento as gr
from etl.lotes import verificar_lote

PARAMETROS = dict(
    semilla=7,
    citas=3000,
    clinicas=3,
    profesionales=8,
    incrementales=4,
    duplicados=0.05,
    atrasadas=0.05,
)


def generar(destino, **cambios):
    return gr.generar(destino, **{**PARAMETROS, **cambios})


def lineas(destino, lote, archivo="citas.jsonl"):
    ruta = destino / "crudo" / "lotes" / lote / archivo
    return [json.loads(l) for l in ruta.read_text(encoding="utf-8").splitlines()]


@pytest.fixture(scope="module")
def conjunto(tmp_path_factory):
    destino = tmp_path_factory.mktemp("rendimiento")
    resumen = generar(destino)
    lotes = [l["lote_id"] for l in resumen["lotes"]]
    return destino, resumen, lotes, {l: lineas(destino, l) for l in lotes}


# ---------- Reproducible ----------


def test_la_misma_semilla_produce_los_mismos_bytes(tmp_path, conjunto):
    destino, _, lotes, _ = conjunto
    generar(tmp_path)
    for lote in lotes:
        assert (tmp_path / "crudo/lotes" / lote / "_MANIFEST.json").read_bytes() == (
            destino / "crudo/lotes" / lote / "_MANIFEST.json"
        ).read_bytes()


def test_otra_semilla_produce_otros_datos(tmp_path, conjunto):
    destino, _, lotes, _ = conjunto
    generar(tmp_path, semilla=8)
    assert (tmp_path / "crudo/lotes" / lotes[0] / "citas.jsonl").read_bytes() != (
        destino / "crudo/lotes" / lotes[0] / "citas.jsonl"
    ).read_bytes()


# ---------- Forma: intercambiable con un lote real ----------


def test_cada_lote_cumple_la_regla_del_consumidor_del_etl(conjunto):
    destino, _, lotes, _ = conjunto
    # La verificación es la del ETL de B (contrato 1, sección 4): manifiesto, conteos y SHA-256.
    manifiestos = [verificar_lote(destino, lote) for lote in lotes]
    assert [m["tipo"] for m in manifiestos] == ["INICIAL"] + ["INCREMENTAL"] * (len(lotes) - 1)
    # Las ventanas encadenan: cada incremental empieza donde terminó el anterior.
    for previo, siguiente in zip(manifiestos, manifiestos[1:]):
        assert siguiente["ventana"]["desde"] == previo["ventana"]["corte"]


def test_las_columnas_son_las_del_extractor_real(conjunto):
    destino, _, lotes, por_lote = conjunto
    columnas_cita = [
        "cita_id",
        "clinica_id",
        "profesional_id",
        "servicio_id",
        "estado",
        "inicio",
        "fin",
        "creada_en",
        "cancelada_en",
        "actualizada_en",
        "cita_origen_id",
        "version",
    ]
    assert all(list(c) == columnas_cita for c in por_lote[lotes[0]])
    assert list(lineas(destino, lotes[0], "clinicas.jsonl")[0]) == [
        "clinica_id",
        "nombre",
        "identificador",
        "zona_horaria",
    ]
    assert list(lineas(destino, lotes[0], "profesionales.jsonl")[0]) == [
        "profesional_id",
        "clinica_id",
        "nombre",
        "especialidad",
        "activo",
    ]
    assert list(lineas(destino, lotes[0], "servicios.jsonl")[0]) == [
        "servicio_id",
        "clinica_id",
        "nombre",
        "especialidad",
        "duracion_minutos",
        "activo",
    ]


# ---------- Realista: lo que el ETL tiene que resolver ----------


def test_tres_clinicas_varias_zonas_y_especialidades(conjunto):
    destino, _, lotes, _ = conjunto
    clinicas = lineas(destino, lotes[0], "clinicas.jsonl")
    assert len(clinicas) == 3 and len({c["zona_horaria"] for c in clinicas}) >= 2
    assert len({p["especialidad"] for p in lineas(destino, lotes[0], "profesionales.jsonl")}) == 4


def test_aparecen_los_cinco_estados(conjunto):
    _, _, _, por_lote = conjunto
    estados = {c["estado"] for filas in por_lote.values() for c in filas}
    assert estados == {"RESERVADA", "ATENDIDA", "AUSENTE", "CANCELADA", "REPROGRAMADA"}


def test_los_incrementales_cambian_citas_de_lotes_anteriores(conjunto):
    _, _, lotes, por_lote = conjunto
    vistas = {c["cita_id"] for c in por_lote[lotes[0]]}
    cambiadas = [
        c
        for lote in lotes[1:]
        for c in por_lote[lote]
        if c["cita_id"] in vistas and c["version"] == 2
    ]
    assert len(cambiadas) > 100


def test_hay_duplicados_exactos_dentro_de_un_lote(conjunto):
    _, _, _, por_lote = conjunto
    repetidas = [
        n
        for filas in por_lote.values()
        for n in Counter(json.dumps(c, sort_keys=True) for c in filas).values()
        if n > 1
    ]
    assert len(repetidas) > 10


def test_hay_versiones_atrasadas(conjunto):
    _, _, lotes, por_lote = conjunto
    v2_en = {c["cita_id"]: lotes.index(l) for l in lotes for c in por_lote[l] if c["version"] == 2}
    atrasadas = [
        c
        for l in lotes
        for c in por_lote[l]
        if c["version"] == 1 and c["cita_id"] in v2_en and lotes.index(l) > v2_en[c["cita_id"]]
    ]
    assert len(atrasadas) > 10


def test_cada_reprogramada_tiene_su_sucesora_y_la_sucesora_no_se_reprograma(conjunto):
    _, _, _, por_lote = conjunto
    ultima = {}
    for filas in por_lote.values():
        for c in filas:
            if c["version"] >= ultima.get(c["cita_id"], {"version": 0})["version"]:
                ultima[c["cita_id"]] = c
    sucesoras = defaultdict(list)
    for c in ultima.values():
        if c["cita_origen_id"]:
            sucesoras[c["cita_origen_id"]].append(c)
    reprogramadas = [c for c in ultima.values() if c["estado"] == "REPROGRAMADA"]
    assert reprogramadas
    for c in reprogramadas:
        [sucesora] = sucesoras[c["cita_id"]]
        assert sucesora["creada_en"] == c["actualizada_en"]  # la misma transacción (RF10)
        assert sucesora["estado"] != "REPROGRAMADA"


def test_las_fechas_caen_dentro_de_dim_fecha_y_cada_cambio_dentro_de_su_ventana(conjunto):
    destino, _, lotes, por_lote = conjunto
    v2_ya_vista = set()
    for lote in lotes:
        ventana = json.loads((destino / "crudo/lotes" / lote / "_MANIFEST.json").read_text())[
            "ventana"
        ]
        for c in por_lote[lote]:
            for campo in ("inicio", "fin", "creada_en"):
                assert (
                    date(2024, 1, 1)
                    <= datetime.fromisoformat(c[campo]).date()
                    <= date(2028, 12, 31)
                )
            # Nada llega antes de ocurrir: todo cambio es anterior al corte de su lote.
            assert c["actualizada_en"] <= ventana["corte"]
            # Y cae dentro de la ventana, salvo las atrasadas (una v1 cuya v2 ya llegó), que a propósito llegan tarde.
            atrasada = c["version"] == 1 and c["cita_id"] in v2_ya_vista
            if ventana["desde"] and not atrasada:
                assert c["actualizada_en"] >= ventana["desde"]
        v2_ya_vista |= {c["cita_id"] for c in por_lote[lote] if c["version"] == 2}


# ---------- El ETL real lo acepta ----------


def test_el_etl_de_b_lo_lee_sin_rechazos(tmp_path):
    """Intercambiable de verdad: el `transformar` de Persona B lee los lotes generados, no rechaza ninguna línea y
    aplica una fila por cita distinta."""
    from etl.sesion import crear_sesion
    from etl.transformar import transformar

    resumen = generar(tmp_path, citas=400)
    lotes = [l["lote_id"] for l in resumen["lotes"]]
    t = transformar(crear_sesion("prueba-generador"), tmp_path, lotes)
    assert t.resumen["leidos"] == resumen["lineas_de_citas"]
    assert t.resumen["rechazados"] == 0 and t.resumen["rechazados_dimensiones"] == 0
    distintas = {c["cita_id"] for l in lotes for c in lineas(tmp_path, l)}
    assert t.resumen["aplicados"] == len(distintas)


# ---------- Línea de comandos ----------


def test_no_pisa_un_conjunto_existente(conjunto, capsys):
    destino, _, _, _ = conjunto
    assert gr.main(["--destino", str(destino), "--citas", "10"]) == 1
    assert "ya tiene lotes" in capsys.readouterr().err


def test_rechaza_parametros_que_no_cumplen_el_enunciado(tmp_path):
    with pytest.raises(SystemExit):
        gr.main(["--destino", str(tmp_path), "--clinicas", "2"])


def test_imprime_una_linea_json(tmp_path, capsys):
    assert gr.main(["--destino", str(tmp_path), "--citas", "50"]) == 0
    salida = capsys.readouterr().out.strip().splitlines()
    assert len(salida) == 1 and json.loads(salida[0])["estado"] == "LISTO"


def test_escribe_con_la_misma_funcion_que_el_extractor():
    # Si alguien copiara la escritura en vez de reutilizarla, los dos formatos podrían separarse sin que nadie lo note.
    assert gr.extraccion.escribir_lote is extraccion.escribir_lote
