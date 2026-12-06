"""Regla del consumidor del contrato 1: solo se lee un lote listo y verificado (E2-3, CA4)."""

import json

import pytest

from conftest import LOTE1, LOTE2, LOTE3, escribir_lote, gc
from etl.lotes import LoteNoListo, carpeta_lotes, leer_lotes, verificar_lote

LOTE = "L20261202T000000Z"


def _cita():
    return gc.cita("A01", gc.C1, 1, 1, "2026-11-10T15:00", "2026-11-05T15:00")


def test_los_lotes_de_control_estan_listos(control):
    for lote in (LOTE1, LOTE2, LOTE3):
        assert verificar_lote(control, lote)["estado"] == "LISTO"


def test_un_lote_en_tmp_no_se_lee(data_root):
    """Una escritura a medias vive en _tmp/: aunque tenga manifiesto, el ETL nunca la ve."""
    escribir_lote(data_root, LOTE, [_cita()], carpeta="_tmp")
    with pytest.raises(LoteNoListo, match="sin manifiesto"):
        verificar_lote(data_root, LOTE)


def test_sin_manifiesto_no_es_un_lote(data_root):
    (escribir_lote(data_root, LOTE, [_cita()]) / "_MANIFEST.json").unlink()
    with pytest.raises(LoteNoListo, match="sin manifiesto"):
        verificar_lote(data_root, LOTE)


@pytest.mark.parametrize(
    "campo, valor, mensaje",
    [
        ("estado", "ESCRIBIENDO", "se esperaba 'LISTO'"),
        ("esquema_version", 2, "esquema_version 2 desconocida"),
        ("lote_id", "L20200101T000000Z", "dice ser del lote"),
        ("tipo", "PARCIAL", "tipo 'PARCIAL'"),
    ],
)
def test_manifiesto_que_no_cumple_el_contrato(data_root, campo, valor, mensaje):
    escribir_lote(data_root, LOTE, [_cita()], **{campo: valor})
    with pytest.raises(LoteNoListo, match=mensaje):
        verificar_lote(data_root, LOTE)


def test_archivo_truncado_no_coincide_con_el_manifiesto(data_root):
    """Simula una escritura interrumpida: el archivo perdió su última línea después de escribirse el manifiesto."""
    carpeta = escribir_lote(data_root, LOTE, [_cita(), _cita()])
    contenido = (carpeta / "citas.jsonl").read_bytes()
    (carpeta / "citas.jsonl").write_bytes(contenido[: contenido.index(b"\n") + 1])
    with pytest.raises(LoteNoListo, match="citas.jsonl no coincide"):
        verificar_lote(data_root, LOTE)


def test_archivo_alterado_con_el_mismo_conteo(data_root):
    """Mismo número de líneas, otro contenido: lo detecta el SHA-256, no el conteo."""
    carpeta = escribir_lote(data_root, LOTE, [_cita()])
    ruta = carpeta / "citas.jsonl"
    ruta.write_text(
        ruta.read_text(encoding="utf-8").replace("RESERVADA", "AUSENTE"), encoding="utf-8"
    )
    with pytest.raises(LoteNoListo, match="citas.jsonl no coincide"):
        verificar_lote(data_root, LOTE)


def test_falta_un_archivo(data_root):
    (escribir_lote(data_root, LOTE, [_cita()]) / "servicios.jsonl").unlink()
    with pytest.raises(LoteNoListo, match="falta servicios.jsonl"):
        verificar_lote(data_root, LOTE)


def test_manifiesto_con_archivos_de_mas_o_de_menos(data_root):
    carpeta = escribir_lote(data_root, LOTE, [_cita()])
    manifiesto = json.loads((carpeta / "_MANIFEST.json").read_text(encoding="utf-8"))
    manifiesto["archivos"] = manifiesto["archivos"][:3]
    (carpeta / "_MANIFEST.json").write_text(json.dumps(manifiesto), encoding="utf-8")
    with pytest.raises(LoteNoListo, match="se esperaban"):
        verificar_lote(data_root, LOTE)


def test_un_lote_malo_impide_leer_todos(spark, control):
    """Con varios lotes, si uno no está listo no se lee ninguno: la ejecución falla antes de que Spark los toque."""
    with pytest.raises(LoteNoListo):
        leer_lotes(spark, control, [LOTE1, "L20990101T000000Z"])


def test_leer_varios_lotes(spark, control):
    """Cada línea queda con su lote y sin modificar; los conteos coinciden con el manifiesto (4.5 del control)."""
    lectura = leer_lotes(spark, control, [LOTE3, LOTE1, LOTE2])
    assert lectura.leidos() == {LOTE1: 13, LOTE2: 15, LOTE3: 2}

    filas = lectura.lineas["cita"].collect()
    for lote in (LOTE1, LOTE2, LOTE3):
        en_disco = (
            (carpeta_lotes(control) / lote / "citas.jsonl").read_text(encoding="utf-8").splitlines()
        )
        assert sorted(f.registro for f in filas if f.lote_id == lote) == sorted(en_disco)
    assert lectura.lineas["clinica"].count() == 9
    assert lectura.lineas["profesional"].where("lote_id = 'L20261222T000000Z'").count() == 6


def test_sin_lotes_no_hay_nada_que_leer(spark, data_root):
    lectura = leer_lotes(spark, data_root, [])
    assert lectura.manifiestos == {}
    assert all(df.count() == 0 for df in lectura.lineas.values())
