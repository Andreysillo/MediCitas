"""Pruebas de `elegir_lotes` (docs/etapa2/06-dag.md, sección 3), con una carpeta de lotes falsa: no necesitan nada más."""

import pytest

import seleccion


@pytest.fixture
def carpeta(tmp_path):
    """Tres lotes listos, una carpeta a medio escribir (sin manifiesto) y algo que no es un lote."""
    for lote in ("L20261125T000000Z", "L20261201T120000Z", "L20261220T000000Z"):
        (tmp_path / lote).mkdir()
        (tmp_path / lote / "_MANIFEST.json").write_text("{}")
    (tmp_path / "L20261221T000000Z").mkdir()  # sin manifiesto: no es un lote
    (tmp_path / "notas").mkdir()
    return tmp_path


def test_sin_parametros_se_aplican_los_pendientes(carpeta):
    assert seleccion.argumentos(carpeta) == "--pendientes"


def test_solo_cuentan_los_lotes_con_manifiesto(carpeta):
    assert seleccion.lotes_listos(carpeta) == [
        "L20261125T000000Z",
        "L20261201T120000Z",
        "L20261220T000000Z",
    ]
    assert seleccion.lotes_listos(carpeta / "no-existe") == []


def test_lista_explicita_ordenada_y_sin_repetidos(carpeta):
    pedido = ["L20261220T000000Z", "L20261125T000000Z", "L20261220T000000Z"]
    assert seleccion.argumentos(carpeta, pedido) == '--lotes "L20261125T000000Z,L20261220T000000Z"'


def test_un_lote_inexistente_o_sin_manifiesto_es_un_error(carpeta):
    with pytest.raises(ValueError, match="L20261221T000000Z"):
        seleccion.argumentos(carpeta, ["L20261221T000000Z"])


def test_periodo_con_ambos_dias_incluidos(carpeta):
    assert (
        seleccion.argumentos(carpeta, desde="2026-12-01", hasta="2026-12-20")
        == '--lotes "L20261201T120000Z,L20261220T000000Z"'
    )
    assert seleccion.argumentos(carpeta, hasta="2026-11-25") == '--lotes "L20261125T000000Z"'


def test_un_periodo_sin_lotes_no_aplica_nada(carpeta):
    assert seleccion.argumentos(carpeta, desde="2027-01-01") == '--lotes ""'


def test_parametros_contradictorios_o_periodo_al_reves_son_un_error(carpeta):
    with pytest.raises(ValueError, match="a la vez"):
        seleccion.argumentos(carpeta, ["L20261125T000000Z"], desde="2026-12-01")
    with pytest.raises(ValueError, match="después de terminar"):
        seleccion.argumentos(carpeta, desde="2026-12-20", hasta="2026-12-01")
