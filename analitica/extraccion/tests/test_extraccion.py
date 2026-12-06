"""Pruebas del extractor contra la base real (E2-1, E2-2, E2-3, E2-4, E2-10; CA2 y CA4).

Cada caso de la tabla de docs/etapa2/02-estrategia-corte.md (sección 7) tiene aquí su prueba. El resultado esperado
sale del contrato y de la estrategia, no de volver a ejecutar el extractor: se lee el lote del disco y se compara.
"""

import hashlib
import json
import threading
import time
from datetime import timedelta

import psycopg
import pytest
from conftest import DSN_ADMIN, DSN_EXTRACTOR, cancelar, crear_cita, otro_segundo

import extraccion

# Las columnas exactas del contrato 1. Si apareciera, por ejemplo, paciente_id, la prueba falla (E2-10).
CAMPOS_CITA = [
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


def extraer(tmp_path):
    return extraccion.extraer(DSN_EXTRACTOR, tmp_path)


def leer(tmp_path, lote_id, archivo="citas.jsonl"):
    ruta = tmp_path / "crudo" / "lotes" / lote_id / archivo
    return [json.loads(linea) for linea in ruta.read_text(encoding="utf-8").splitlines()]


def citas_del_lote(tmp_path, lote_id) -> dict[str, dict]:
    return {c["cita_id"]: c for c in leer(tmp_path, lote_id)}


def checkpoint(tmp_path):
    ruta = tmp_path / "control" / "extraccion_checkpoint.json"
    return json.loads(ruta.read_text()) if ruta.exists() else None


def lotes(tmp_path):
    return sorted(p.name for p in (tmp_path / "crudo" / "lotes").iterdir())


# ---------- Carga inicial y formato (E2-1, E2-3, E2-4) ----------


def test_carga_inicial_trae_la_cita_un_manifiesto_valido_y_mueve_el_checkpoint(
    tmp_path, admin, clinica
):
    cita = crear_cita(admin, clinica)

    r = extraer(tmp_path)

    assert r["tipo"] == "INICIAL" and r["desde"] is None
    carpeta = tmp_path / "crudo" / "lotes" / r["lote_id"]
    manifiesto = json.loads((carpeta / "_MANIFEST.json").read_text(encoding="utf-8"))
    assert manifiesto["estado"] == "LISTO" and manifiesto["esquema_version"] == 1
    assert manifiesto["ventana"] == {"desde": None, "corte": r["corte"]}
    # El manifiesto describe lo que hay en el disco: conteo y SHA-256 de cada archivo.
    for archivo in manifiesto["archivos"]:
        contenido = (carpeta / archivo["nombre"]).read_bytes()
        assert contenido.count(b"\n") == archivo["registros"]
        assert hashlib.sha256(contenido).hexdigest() == archivo["sha256"]
    assert not any((tmp_path / "crudo" / "_tmp").iterdir())

    fila = citas_del_lote(tmp_path, r["lote_id"])[str(cita)]
    assert list(fila) == CAMPOS_CITA
    assert fila["estado"] == "RESERVADA" and fila["version"] == 1
    assert fila["inicio"].endswith("Z") and fila["cancelada_en"] is None

    # Las dimensiones vienen completas y con los nombres del contrato.
    clinicas = {c["clinica_id"]: c for c in leer(tmp_path, r["lote_id"], "clinicas.jsonl")}
    assert clinicas[str(clinica["clinica"])]["zona_horaria"] == "America/Costa_Rica"
    profesionales = {
        p["profesional_id"]: p for p in leer(tmp_path, r["lote_id"], "profesionales.jsonl")
    }
    assert profesionales[str(clinica["profesional"])] == {
        "profesional_id": str(clinica["profesional"]),
        "clinica_id": str(clinica["clinica"]),
        "nombre": "Dra. Prueba",
        "especialidad": "General",
        "activo": True,
    }

    assert checkpoint(tmp_path) == {"ultimo_lote_id": r["lote_id"], "ultimo_corte": r["corte"]}


# ---------- Incremental (E2-2) ----------


def test_una_cita_cancelada_despues_de_un_lote_llega_en_el_siguiente_con_version_2(
    tmp_path, admin, clinica
):
    cancelada = crear_cita(admin, clinica)
    quieta = crear_cita(admin, clinica)
    primero = extraer(tmp_path)

    cancelar(admin, clinica, cancelada)
    otro_segundo()
    segundo = extraer(tmp_path)

    assert segundo["tipo"] == "INCREMENTAL" and segundo["desde"] == primero["corte"]
    citas = citas_del_lote(tmp_path, segundo["lote_id"])
    assert citas[str(cancelada)]["estado"] == "CANCELADA" and citas[str(cancelada)]["version"] == 2
    # El incremental trae solo lo que cambió: la cita que nadie tocó no se vuelve a leer.
    assert str(quieta) not in citas


def test_el_limite_inferior_es_inclusivo_una_marca_igual_al_corte_se_relee(
    tmp_path, admin, clinica
):
    en_el_corte = crear_cita(admin, clinica)
    marca = admin.execute(
        "SELECT actualizada_en FROM cita WHERE id = %s", (en_el_corte,)
    ).fetchone()["actualizada_en"]
    # Una cita escrita un microsegundo antes del corte anterior ya estaba en ese lote: no se relee.
    antes = crear_cita(admin, clinica, actualizada_en=marca - timedelta(microseconds=1))
    (tmp_path / "control").mkdir()
    (tmp_path / "control" / "extraccion_checkpoint.json").write_text(
        json.dumps({"ultimo_lote_id": "L-anterior", "ultimo_corte": extraccion._iso(marca)})
    )

    r = extraer(tmp_path)

    citas = citas_del_lote(tmp_path, r["lote_id"])
    assert str(en_el_corte) in citas
    assert str(antes) not in citas


# ---------- Transacciones concurrentes (E2-2, CA4) ----------


def test_una_escritura_en_curso_se_espera_y_entra_en_el_mismo_lote(tmp_path, clinica):
    """La confirmación tardía: la cita se escribe ANTES de que el extractor pida la pausa, pero confirma DESPUÉS.
    El extractor la espera y la incluye; con una ventana ingenua se perdería para siempre."""
    resultado = {}
    with psycopg.connect(DSN_ADMIN) as escritor:
        cita = crear_cita(escritor, clinica)  # escrita, sin confirmar
        hilo = threading.Thread(target=lambda: resultado.update(extraer(tmp_path)))
        hilo.start()
        time.sleep(0.5)
        assert hilo.is_alive(), "el extractor debía esperar a la transacción en curso"
        escritor.commit()
    hilo.join(timeout=10)

    assert str(cita) in citas_del_lote(tmp_path, resultado["lote_id"])


def test_una_escritura_durante_la_pausa_espera_y_cae_despues_del_corte(tmp_path, admin, clinica):
    """Mientras el extractor tiene la pausa, una reserva nueva espera; al soltarla, escribe con una marca posterior al
    corte, así que entra en el lote siguiente y no en uno que ya se cerró."""
    with psycopg.connect(DSN_EXTRACTOR) as extractor:
        corte = extractor.execute("SELECT extraccion_tomar_corte()").fetchone()[0]

        def reservar():
            with psycopg.connect(DSN_ADMIN, autocommit=True) as con:
                resultado["cita"] = crear_cita(con, clinica)

        resultado = {}
        hilo = threading.Thread(target=reservar)
        hilo.start()
        time.sleep(0.5)
        assert hilo.is_alive(), "la reserva debía esperar a que terminara la pausa"
        extractor.commit()  # suelta la pausa
    hilo.join(timeout=10)

    marca = admin.execute(
        "SELECT actualizada_en FROM cita WHERE id = %s", (resultado["cita"],)
    ).fetchone()["actualizada_en"]
    assert marca > corte
    # Y el lote que empieza en ese corte la trae.
    (tmp_path / "control").mkdir()
    (tmp_path / "control" / "extraccion_checkpoint.json").write_text(
        json.dumps({"ultimo_lote_id": "L-anterior", "ultimo_corte": extraccion._iso(corte)})
    )
    assert str(resultado["cita"]) in citas_del_lote(tmp_path, extraer(tmp_path)["lote_id"])


def test_si_la_pausa_no_llega_en_2_segundos_desiste_sin_escribir_nada(tmp_path, clinica):
    with psycopg.connect(DSN_ADMIN) as escritor:
        crear_cita(escritor, clinica)  # retiene `cita` sin confirmar
        inicio = time.perf_counter()
        with pytest.raises(psycopg.errors.LockNotAvailable):
            extraer(tmp_path)
        espera = time.perf_counter() - inicio
        escritor.rollback()

    assert (
        1.5 < espera < 4
    ), f"debía rendirse a los 2 s (lock_timeout del rol), tardó {espera:.1f} s"
    assert lotes(tmp_path) == [] and checkpoint(tmp_path) is None


# ---------- Recuperación (E2-3, CA4) ----------


def test_si_muere_al_escribir_archivos_no_hay_lote_y_el_reintento_repite_la_ventana(
    tmp_path, admin, clinica, monkeypatch
):
    primero = extraer(tmp_path)
    cita = crear_cita(admin, clinica)
    otro_segundo()

    monkeypatch.setenv("FALLAR_EXTRACCION_EN", "archivos")
    with pytest.raises(extraccion.FallaInyectada):
        extraer(tmp_path)

    # Quedaron archivos a medias en _tmp/, sin manifiesto, y ningún lote nuevo: un archivo incompleto no es un lote.
    a_medias = list((tmp_path / "crudo" / "_tmp").iterdir())
    assert len(a_medias) == 1 and not (a_medias[0] / "_MANIFEST.json").exists()
    assert lotes(tmp_path) == [primero["lote_id"]]
    assert checkpoint(tmp_path)["ultimo_lote_id"] == primero["lote_id"]

    monkeypatch.delenv("FALLAR_EXTRACCION_EN")
    otro_segundo()
    reintento = extraer(tmp_path)

    assert reintento["desde"] == primero["corte"]  # la misma ventana: nada se saltó
    assert str(cita) in citas_del_lote(tmp_path, reintento["lote_id"])
    assert not any((tmp_path / "crudo" / "_tmp").iterdir())  # el intento interrumpido se descartó


def test_un_lote_que_no_coincide_con_el_disco_no_se_publica(tmp_path, admin, clinica, monkeypatch):
    """Si lo que el extractor cree haber escrito no es lo que quedó en el disco, el lote no aparece en lotes/ y el punto
    de control no se mueve. Se simula haciendo que el manifiesto anuncie una cita más de las escritas.
    """
    crear_cita(admin, clinica)
    original = extraccion._escribir_jsonl

    def con_una_de_mas(ruta, filas):
        resumen = original(ruta, filas)
        return (
            {**resumen, "registros": resumen["registros"] + 1}
            if ruta.name == "citas.jsonl"
            else resumen
        )

    monkeypatch.setattr(extraccion, "_escribir_jsonl", con_una_de_mas)
    with pytest.raises(RuntimeError, match="no coincide con el manifiesto"):
        extraer(tmp_path)
    assert lotes(tmp_path) == [] and checkpoint(tmp_path) is None


def test_si_muere_tras_renombrar_el_reintento_relee_la_misma_ventana(
    tmp_path, admin, clinica, monkeypatch
):
    primero = extraer(tmp_path)
    cita = crear_cita(admin, clinica)
    otro_segundo()

    monkeypatch.setenv("FALLAR_EXTRACCION_EN", "renombrado")
    with pytest.raises(extraccion.FallaInyectada):
        extraer(tmp_path)
    # El lote quedó listo, pero el punto de control no se movió.
    huerfano = [l for l in lotes(tmp_path) if l != primero["lote_id"]]
    assert len(huerfano) == 1 and str(cita) in citas_del_lote(tmp_path, huerfano[0])
    assert checkpoint(tmp_path)["ultimo_lote_id"] == primero["lote_id"]

    monkeypatch.delenv("FALLAR_EXTRACCION_EN")
    otro_segundo()
    reintento = extraer(tmp_path)

    # Relectura, no pérdida: la cita viene en los dos lotes, con la misma versión, y el ETL la aplica una vez.
    assert reintento["desde"] == primero["corte"]
    assert (
        citas_del_lote(tmp_path, reintento["lote_id"])[str(cita)]
        == citas_del_lote(tmp_path, huerfano[0])[str(cita)]
    )
    assert checkpoint(tmp_path)["ultimo_lote_id"] == reintento["lote_id"]
