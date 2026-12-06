"""Publicación: validación del staging, bloqueo, registro y rollback (E2-7, E2-8, CA4).

Sin metastore: `Espia` anota qué se le pide al catálogo y en qué estado estaba la capa en ese momento. El recorrido con el
Hive Metastore y el Thrift Server reales está en docs/etapa2/05-publicacion-recuperacion.md, sección 7.
"""

import hashlib
import json
import shutil

import pytest
from pyspark.sql import functions as F

from conftest import LOTE1, LOTE2, LOTE3, gc
from etl import __main__ as comandos
from etl import esquemas as E
from etl import publicacion, rutas
from etl.catalogo import SinCatalogo
from etl.publicacion import publicar, recuperar
from etl.transformar import transformar
from etl.validacion import StagingInvalido, problemas, validar

NOVIEMBRE, DICIEMBRE = "anio_mes_atencion=2026-11", "anio_mes_atencion=2026-12"
# Entradas del diario del lote 2: dos particiones del hecho, tres dimensiones y la cuarentena.
ENTRADAS_LOTE_2 = 6


class Espia(SinCatalogo):
    def __init__(self, spark, raiz):
        self.spark, self.raiz, self.llamadas = spark, raiz, []

    def sincronizar_particiones(self):
        self.llamadas.append(("particiones", _capa(self.spark, self.raiz)))

    def refrescar(self, tablas):
        self.llamadas.append((tuple(tablas), _capa(self.spark, self.raiz)))


def _tabla(spark, raiz, nombre):
    return spark.read.schema(E.TABLAS[nombre]).parquet(str(rutas.tabla(raiz, nombre)))


def _capa(spark, raiz):
    """Las filas de etl_ultima_carga: el candado de Superset solo abre con exactamente una, DISPONIBLE."""
    return [
        (f.ultimo_lote_id, f.estado_capa) for f in _tabla(spark, raiz, "etl_ultima_carga").collect()
    ]


def _estado_lotes(spark, raiz):
    return {f.lote_id: f.estado_aplicacion for f in _tabla(spark, raiz, "etl_lote").collect()}


def _estado_particiones(spark, raiz):
    return {
        (f.lote_id, f.particion): f.estado for f in _tabla(spark, raiz, "etl_publicacion").collect()
    }


def _foto(raiz):
    """Los bytes de todo lo que leen los indicadores (hecho, dimensiones y cuarentena)."""
    return {
        str(p.relative_to(rutas.warehouse(raiz))): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in rutas.warehouse(raiz).rglob("*.parquet")
        if p.relative_to(rutas.warehouse(raiz)).parts[0] not in publicacion.TABLAS_DE_CONTROL
    }


def _limpio(raiz):
    """No queda nada de una publicación en curso."""
    return not rutas.diario(raiz).exists() and not rutas.respaldo_raiz(raiz).exists()


@pytest.fixture(scope="module")
def plantilla(spark, tmp_path_factory):
    """El lote 1 publicado y el lote 2 transformado y validado, listo para publicar. Cada prueba usa su copia."""
    raiz = tmp_path_factory.mktemp("plantilla")
    for lote in gc.LOTES:
        gc.escribir_lote(raiz / "crudo" / "lotes", *lote)
    transformar(spark, raiz, [LOTE1])
    validar(spark, raiz, [LOTE1])
    publicar(spark, raiz, [LOTE1], SinCatalogo(), "corrida-1")
    transformar(spark, raiz, [LOTE2])
    validar(spark, raiz, [LOTE2])
    return raiz


@pytest.fixture
def listo(plantilla, tmp_path):
    return shutil.copytree(plantilla, tmp_path / "data")


# ---------------------------------------------------------------- publicar


def test_publicar_el_lote_2(spark, listo):
    assert _capa(spark, listo) == [(LOTE1, "DISPONIBLE")]
    assert _estado_particiones(spark, listo)[(LOTE2, NOVIEMBRE)] == "PREPARADA"
    espia = Espia(spark, listo)
    assert publicar(spark, listo, [LOTE2], espia, "corrida-2") == {
        "estado": "OK",
        "accion": "COMPLETADA",
        "lotes": [LOTE2],
        "aplicados": 9,
        "particiones": [NOVIEMBRE, DICIEMBRE],
    }

    # Las consultas están bloqueadas desde antes del intercambio hasta que el Thrift Server leyó lo nuevo.
    datos = ("dim_clinica", "dim_profesional", "dim_servicio", "etl_cuarentena", "fact_cita")
    assert espia.llamadas == [
        (("etl_ultima_carga",), [(LOTE1, "PUBLICANDO")]),
        ("particiones", [(LOTE1, "PUBLICANDO")]),
        (datos, [(LOTE1, "PUBLICANDO")]),
        (tuple(publicacion.TABLAS_DE_CONTROL), [(LOTE2, "DISPONIBLE")]),
    ]

    # Sección 4.5 del conjunto de control.
    assert _tabla(spark, listo, "fact_cita").count() == 18
    assert _tabla(spark, listo, "etl_cuarentena").count() == 3
    lote = _tabla(spark, listo, "etl_lote").where(F.col("lote_id") == LOTE2).first()
    assert (
        lote.tipo,
        lote.registros_leidos,
        lote.registros_validos,
        lote.registros_rechazados,
        lote.registros_aplicados,
        lote.estado_aplicacion,
        lote.dag_run_id,
    ) == ("INCREMENTAL", 15, 12, 3, 9, "APLICADO", "corrida-2")
    assert None not in (lote.ventana_desde, lote.corte, lote.iniciado_en, lote.terminado_en)
    assert _estado_lotes(spark, listo) == {LOTE1: "APLICADO", LOTE2: "APLICADO"}
    assert set(_estado_particiones(spark, listo).values()) == {"PUBLICADA"}
    assert _limpio(listo) and not rutas.staging(listo, LOTE2).exists()


def test_reprocesar_un_lote_viejo_no_retrocede_la_ultima_carga(spark, listo):
    """CA3: el lote 1 otra vez, después del 2. No cambia ninguna partición y el último lote sigue siendo el 2."""
    publicar(spark, listo, [LOTE2], SinCatalogo())
    hecho = {k: v for k, v in _foto(listo).items() if k.startswith("fact_cita")}
    transformar(spark, listo, [LOTE1])
    validar(spark, listo, [LOTE1])
    resultado = publicar(spark, listo, [LOTE1], SinCatalogo())
    assert (resultado["aplicados"], resultado["particiones"]) == (0, [])
    assert {k: v for k, v in _foto(listo).items() if k.startswith("fact_cita")} == hecho
    assert _capa(spark, listo) == [(LOTE2, "DISPONIBLE")]


# ---------------------------------------------------------------- rollback


@pytest.mark.parametrize("entrada", [1, ENTRADAS_LOTE_2])
def test_una_falla_a_mitad_se_revierte(spark, listo, monkeypatch, entrada):
    """CA4: tras la falla las consultas quedan bloqueadas; la recuperación deja los mismos bytes que había antes."""
    antes = _foto(listo)
    monkeypatch.setenv("FALLAR_TRAS_ENTRADA", str(entrada))
    with pytest.raises(RuntimeError, match="simulada"):
        publicar(spark, listo, [LOTE2], SinCatalogo())
    assert len(rutas.leer_json(rutas.diario(listo))["particiones"]) == ENTRADAS_LOTE_2
    assert _foto(listo) != antes
    assert _capa(spark, listo) == [(LOTE1, "PUBLICANDO")]

    espia = Espia(spark, listo)
    assert recuperar(spark, listo, espia)["accion"] == "REVERTIDA"
    assert _foto(listo) == antes
    assert _capa(spark, listo) == [(LOTE1, "DISPONIBLE")]
    assert espia.llamadas[0] == (
        "particiones",
        [(LOTE1, "PUBLICANDO")],
    )  # sigue bloqueado mientras se revierte
    assert _estado_lotes(spark, listo) == {LOTE1: "APLICADO", LOTE2: "PENDIENTE"}
    assert _estado_particiones(spark, listo)[(LOTE2, DICIEMBRE)] == "REVERTIDA"
    assert _limpio(listo)
    assert recuperar(spark, listo, SinCatalogo()) == {"estado": "OK", "accion": "NADA"}


def test_el_reintento_de_publicar_revierte_y_publica(spark, listo, monkeypatch):
    """Airflow reintenta la tarea sin pasar por `recuperar` ni por `transformar`."""
    monkeypatch.setenv("FALLAR_TRAS_ENTRADA", "3")
    with pytest.raises(RuntimeError, match="simulada"):
        publicar(spark, listo, [LOTE2], SinCatalogo())
    monkeypatch.delenv("FALLAR_TRAS_ENTRADA")
    assert publicar(spark, listo, [LOTE2], SinCatalogo())["aplicados"] == 9
    assert _tabla(spark, listo, "fact_cita").count() == 18
    assert _capa(spark, listo) == [(LOTE2, "DISPONIBLE")] and _limpio(listo)


def test_una_falla_en_la_carga_inicial_no_deja_nada_visible(spark, control, monkeypatch):
    """Entradas nuevas: no tienen respaldo, revertirlas es quitarlas."""
    transformar(spark, control, [LOTE1])
    validar(spark, control, [LOTE1])
    monkeypatch.setenv("FALLAR_TRAS_ENTRADA", "4")
    with pytest.raises(RuntimeError, match="simulada"):
        publicar(spark, control, [LOTE1], SinCatalogo())
    assert _foto(control)
    recuperar(spark, control, SinCatalogo())
    assert _foto(control) == {}
    assert _capa(spark, control) == []


def test_una_falla_despues_de_completar_no_revierte(spark, listo, monkeypatch):
    """Con el diario en COMPLETADA lo nuevo ya está entero: la recuperación termina lo que faltaba."""

    def muere(*_):
        raise RuntimeError("muere antes de habilitar las consultas")

    with monkeypatch.context() as m:
        m.setattr(publicacion.control, "registrar_lotes", muere)
        with pytest.raises(RuntimeError, match="muere"):
            publicar(spark, listo, [LOTE2], SinCatalogo())
    assert _capa(spark, listo) == [(LOTE1, "PUBLICANDO")]
    assert recuperar(spark, listo, SinCatalogo())["accion"] == "COMPLETADA"
    assert _tabla(spark, listo, "fact_cita").count() == 18
    assert _capa(spark, listo) == [(LOTE2, "DISPONIBLE")]
    assert _estado_lotes(spark, listo)[LOTE2] == "APLICADO" and _limpio(listo)


# ---------------------------------------------------------------- validar


def test_la_validacion_detecta_cada_regla(spark, listo):
    """Un staging dañado a propósito: una regla del contrato 2 (sección 5) por cada daño."""
    staging = rutas.staging(listo, LOTE2)
    resumen = rutas.leer_json(staging / "metricas.json")
    assert problemas(spark, listo, staging, resumen) == {}

    noviembre = staging / "fact_cita" / NOVIEMBRE
    filas = (
        spark.read.schema(E.FACT_CITA)
        .parquet(str(staging / "fact_cita"))
        .where("anio_mes_atencion = '2026-11'")
    )
    es = {c: F.col("cita_id") == gc.cid(c) for c in ("A01", "A02", "A03", "B01", "B02")}
    danada = (
        filas.where(~es["A01"])  # desaparece
        .unionByName(filas.where(es["A02"]))  # repetida
        .withColumn("creada_en", F.when(~es["A03"], F.col("creada_en")))  # obligatorio nulo
        .withColumn(
            "es_ausente", F.when(es["B01"], 1).otherwise(F.col("es_ausente"))
        )  # dos banderas
        .withColumn("servicio_key", F.when(es["B02"], 99).otherwise(F.col("servicio_key")))
        .withColumn(
            "fecha_atencion_key", F.when(es["B02"], 20990101).otherwise(F.col("fecha_atencion_key"))
        )
    )
    danada.drop("anio_mes_atencion").coalesce(1).write.parquet(str(staging / "danada"))
    shutil.rmtree(noviembre)
    (staging / "danada").rename(noviembre)
    clinicas = spark.read.schema(E.DIM["clinica"]).parquet(str(staging / "dim_clinica"))
    repetida = clinicas.unionByName(clinicas.where("clinica_key = 1")).coalesce(1)
    repetida.write.parquet(str(staging / "repetida"))
    shutil.rmtree(staging / "dim_clinica")
    (staging / "repetida").rename(staging / "dim_clinica")

    assert problemas(spark, listo, staging, resumen) == {
        "unicidad: cita repetida en fact_cita": 1,
        "obligatorios: columna nula en fact_cita": 1,
        "banderas: no hay exactamente una de estado": 1,
        "conservación: cita publicada que desaparece": 1,
        "unicidad: clinica_id repetido en dim_clinica": 1,
        "unicidad: clinica_key repetido en dim_clinica": 1,
        "referencias: servicio_key de fact_cita no existe en dim_servicio": 1,
        "referencias: fecha de fact_cita no existe en dim_fecha": 1,
    }

    with pytest.raises(StagingInvalido, match="no pasó la validación"):
        validar(spark, listo, [LOTE2])
    assert _estado_lotes(spark, listo)[LOTE2] == "FALLIDO"


def test_no_se_publica_un_staging_sin_validar_ni_de_otros_lotes(spark, listo):
    antes = _foto(listo)
    with pytest.raises(StagingInvalido, match="no de"):
        publicar(spark, listo, [LOTE1, LOTE2], SinCatalogo())
    (rutas.staging(listo, LOTE2) / "_VALIDADO").unlink()
    with pytest.raises(StagingInvalido, match="no está validado"):
        publicar(spark, listo, [LOTE2], SinCatalogo())
    assert _foto(listo) == antes and _limpio(listo)


# ---------------------------------------------------------------- los comandos del DAG


def test_comandos(spark, listo, monkeypatch):
    """`--pendientes` son los lotes listos que etl_lote no tiene como aplicados, y las fases se pasan la lista."""
    monkeypatch.setenv("DATA_ROOT", str(listo))
    monkeypatch.setattr(comandos, "crear_sesion", lambda *_, **__: spark)
    monkeypatch.setattr(type(spark), "stop", lambda _: None)  # la sesión es de todas las pruebas

    t = comandos.ejecutar(["transformar", "--pendientes"])
    assert t["lotes"] == [LOTE2, LOTE3]
    assert "\n" not in json.dumps(t)
    lista = ",".join(t["lotes"])
    assert comandos.ejecutar(["validar", "--lotes", lista]) == {
        "estado": "OK",
        "lotes": [LOTE2, LOTE3],
    }
    assert (
        comandos.ejecutar(["publicar", "--lotes", lista])["aplicados"] == 9
    )  # A08 cambia en los dos
    assert comandos.ejecutar(["transformar", "--pendientes"])["lotes"] == []


def test_sin_nada_que_hacer_no_arranca_spark(data_root, monkeypatch):
    monkeypatch.setenv("DATA_ROOT", str(data_root))
    monkeypatch.setattr(comandos, "crear_sesion", lambda *_, **__: pytest.fail("arrancó Spark"))
    assert comandos.ejecutar(["recuperar"]) == {"estado": "OK", "accion": "NADA"}
    for fase in ("transformar", "validar", "publicar"):
        resultado = comandos.ejecutar([fase, "--lotes", ""])
        assert (resultado["estado"], resultado["lotes"]) == ("OK", [])
