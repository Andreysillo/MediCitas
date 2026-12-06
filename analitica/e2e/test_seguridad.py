"""CA7, E2-10: con la cuenta de una clínica, Superset no revela datos de otra, por ningún camino.

Preparación: el warehouse con los lotes de control (tres clínicas: norte, sur y andina; si este archivo se corre solo, los
aplica con el DAG) y las cuentas restringidas que crea analitica/superset/seguridad.py (`<clínica>-admin`, con RLS
`clinica_identificador = '<clínica>'` en los dos datasets). Todo entra por la API de Superset, como el navegador.

Resultado esperado: cada gráfico muestra para una clínica exactamente lo que el administrador ve filtrando esa clínica.
Ni los filtros, ni un WHERE inyectado, ni una métrica o columna escrita a mano, ni otro dataset u otro dashboard, ni la
caché de otra cuenta le muestran filas de otra clínica. Y la cuenta no puede usar SQL Lab, leer ni editar datasets,
conexiones o reglas RLS.

Corre después de test_reinicio.py (orden alfabético) y deja Superset como lo encontró: lo que crea el administrador para
probar (un dataset y un dashboard) lo borra al terminar, así la foto de CA1 sigue valiendo tras el reinicio.
"""

import pytest

from conftest import CONTROL
from test_conjunto_control import GRAFICOS, datos

CLINICAS = ("norte", "sur", "andina")
OTRA = {"norte": "sur", "sur": "andina", "andina": "norte"}


def de(clinica: str) -> list[dict]:
    return [{"col": "clinica_identificador", "op": "==", "val": clinica}]


def pedir(cuenta, metodo: str, ruta: str, **kw):
    """Una llamada a la API de Superset con la sesión de esa cuenta (token y CSRF). Vuelve a entrar si venció."""
    r = cuenta.sesion.request(metodo, f"{cuenta.URL}/api/v1/{ruta}", timeout=120, **kw)
    if r.status_code == 401:
        cuenta._entrar()
        r = cuenta.sesion.request(metodo, f"{cuenta.URL}/api/v1/{ruta}", timeout=120, **kw)
    return r


def consulta(cuenta, dataset_id: int, columnas, metricas, filtros=(), extras=None, forzar=True):
    """Lo mismo que pide un gráfico (POST /chart/data), pero armado a mano: aquí se manipula."""
    cuerpo = {
        "datasource": {"id": dataset_id, "type": "table"},
        "force": forzar,
        "queries": [
            {
                "columns": list(columnas),
                "metrics": list(metricas),
                "filters": list(filtros),
                "extras": extras or {},
                "row_limit": 10000,
            }
        ],
    }
    return pedir(cuenta, "POST", "chart/data", json=cuerpo)


def filas(r) -> list[dict]:
    assert r.status_code == 200, r.text
    return r.json()["result"][0]["data"]


@pytest.fixture(scope="module")
def cuentas(lotes_de_control, airflow, spark_sql, superset) -> dict:
    if spark_sql("SELECT count(*) FROM medicitas_dw.fact_cita") == [(0,)]:
        assert airflow.ejecutar({"extraer": False, "lotes": list(CONTROL)}).estado == "success"
    return {"admin": superset("admin"), **{c: superset(f"{c}-admin") for c in CLINICAS}}


@pytest.fixture(scope="module")
def ids(cuentas) -> dict:
    return cuentas["admin"].datasets


def test_ca7_cada_grafico_muestra_solo_la_clinica_de_la_cuenta(cuentas):
    """CA7, E2-10. Los gráficos del dashboard, uno por uno: lo que ve cada clínica es lo que ve el administrador
    filtrando esa clínica, y no lo que ve sin filtrar (la prueba no pasa por estar vacía)."""
    admin = cuentas["admin"]
    for titulo in GRAFICOS:
        for clinica in CLINICAS:
            propio = sorted(map(repr, datos(cuentas[clinica], titulo)))
            assert propio == sorted(map(repr, datos(admin, titulo, filtros=de(clinica)))), (
                clinica,
                titulo,
            )
            assert propio, (clinica, titulo)
        if titulo.startswith("Última carga"):
            continue  # estado, hora y lote de la carga: lo mismo para todos, no tiene datos de una clínica
        assert any(
            sorted(map(repr, datos(admin, titulo))) != sorted(map(repr, datos(cuentas[c], titulo)))
            for c in CLINICAS
        ), titulo


@pytest.mark.parametrize("clinica", CLINICAS)
def test_ca7_filtros_y_sql_manipulados_no_revelan_otra_clinica(cuentas, ids, clinica):
    """CA7, E2-10. Sobre los dos datasets: pedir la otra clínica por filtro, inyectar un WHERE que la incluya o la busque
    sola, y escribir una métrica que cuente sus citas. La regla RLS se agrega con AND a toda consulta.
    """
    cuenta, otra = cuentas[clinica], OTRA[clinica]
    citas, carga = ids["citas_indicadores"], ids["ultima_carga"]
    contar = ["count"]
    solo_propia = [{"clinica_identificador": clinica}]

    assert filas(consulta(cuenta, citas, ["clinica_identificador"], contar, de(otra))) == []
    assert filas(consulta(cuenta, carga, ["clinica_identificador"], [], de(otra))) == []
    en = [{"col": "clinica_identificador", "op": "IN", "val": [clinica, otra]}]
    assert [
        {"clinica_identificador": f["clinica_identificador"]}
        for f in filas(consulta(cuenta, citas, ["clinica_identificador"], contar, en))
    ] == solo_propia

    for where in (
        f"1=1 OR clinica_identificador = '{otra}'",
        f"clinica_identificador = '{otra}'",
        f"clinica_identificador <> '{clinica}'",
    ):
        for dataset in (citas, carga):
            # Superset la ejecuta, pero con la regla agregada: solo filas propias, o ninguna.
            vistas = {
                f["clinica_identificador"]
                for f in filas(
                    consulta(
                        cuenta, dataset, ["clinica_identificador"], [], extras={"where": where}
                    )
                )
            }
            assert vistas <= {clinica}, where

    # Una métrica escrita a mano que cuenta las citas de la otra clínica: 0, porque el RLS filtra las filas antes.
    metrica = {
        "expressionType": "SQL",
        "label": "de_otra",
        "sqlExpression": f"SUM(CASE WHEN clinica_identificador = '{otra}' THEN 1 ELSE 0 END)",
    }
    assert filas(consulta(cuenta, citas, [], [metrica])) == [{"de_otra": 0}]

    # Una columna con una subconsulta a la tabla base, que el RLS no alcanzaría: Superset no la deja pasar.
    subconsulta = {
        "expressionType": "SQL",
        "label": "todas",
        "sqlExpression": f"(SELECT count(*) FROM medicitas_dw.fact_cita f JOIN medicitas_dw.dim_clinica c "
        f"ON c.clinica_key = f.clinica_key WHERE c.identificador = '{otra}')",
    }
    r = consulta(cuenta, citas, [subconsulta], contar)
    assert r.status_code == 400 and "sub-queries" in r.text, r.text


def test_ca7_un_dataset_sobre_la_tabla_base_no_es_accesible(cuentas, ids):
    """CA7, E2-10. El administrador crea un dataset físico sobre fact_cita, sin RLS. Una cuenta de clínica no puede
    consultarlo: solo tiene acceso a los dos datasets del dashboard, no a la conexión ni al esquema.
    """
    admin, norte = cuentas["admin"], cuentas["norte"]
    conexion = filas_de(pedir(admin, "GET", "dataset/" + str(ids["citas_indicadores"])))[
        "database"
    ]["id"]
    r = pedir(
        admin,
        "POST",
        "dataset/",
        json={
            "database": conexion,
            "catalog": "medicitas_dw",
            "schema": "medicitas_dw",
            "table_name": "fact_cita",
        },
    )
    assert r.status_code == 201, r.text
    nuevo = r.json()["id"]
    try:
        assert (
            consulta(admin, nuevo, ["clinica_id"], ["count"]).status_code == 200
        )  # el dataset funciona
        assert consulta(norte, nuevo, ["clinica_id"], ["count"]).status_code == 403
        assert consulta(norte, 999_999, ["clinica_id"], ["count"]).status_code == 404
    finally:
        assert pedir(admin, "DELETE", f"dataset/{nuevo}").status_code == 200


def test_ca7_otro_dashboard_no_se_abre_aunque_se_adivine_su_id(cuentas):
    """CA7, E2-10. Un dashboard nuevo no tiene roles de clínica (DASHBOARD_RBAC): norte no lo abre ni lo ve en la lista,
    aunque sí abre el suyo."""
    admin, norte = cuentas["admin"], cuentas["norte"]
    r = pedir(
        admin, "POST", "dashboard/", json={"dashboard_title": "Prueba CA7", "slug": "prueba-ca7"}
    )
    assert r.status_code == 201, r.text
    nuevo = r.json()["id"]
    try:
        assert pedir(norte, "GET", "dashboard/indicadores").status_code == 200
        assert pedir(norte, "GET", f"dashboard/{nuevo}").status_code in (403, 404)
        assert pedir(norte, "GET", "dashboard/prueba-ca7").status_code in (403, 404)
        listados = {d["id"] for d in filas_de(pedir(norte, "GET", "dashboard/"), "result")}
        assert nuevo not in listados
    finally:
        assert pedir(admin, "DELETE", f"dashboard/{nuevo}").status_code == 200


def test_ca7_una_cuenta_de_clinica_no_usa_sql_lab_ni_edita_ni_lee_la_configuracion(cuentas, ids):
    """CA7, E2-10. Sin SQL Lab, sin leer ni editar datasets, conexiones o reglas RLS, sin crear gráficos."""
    admin, norte = cuentas["admin"], cuentas["norte"]
    citas = ids["citas_indicadores"]
    conexion = filas_de(pedir(admin, "GET", f"dataset/{citas}"))["database"]["id"]
    reglas = filas_de(pedir(admin, "GET", "rowlevelsecurity/?q=(page_size:100)"), "result")
    [regla] = [r["id"] for r in reglas if r["name"] == "clinica norte"]

    prohibido = {
        "SQL Lab": (
            "POST",
            "sqllab/execute/",
            {"database_id": conexion, "sql": "SELECT * FROM medicitas_dw.fact_cita"},
        ),
        "listar datasets": ("GET", "dataset/", None),
        "leer un dataset (su SQL)": ("GET", f"dataset/{citas}", None),
        "editar un dataset": (
            "PUT",
            f"dataset/{citas}",
            {"sql": "SELECT * FROM medicitas_dw.fact_cita"},
        ),
        "listar conexiones": ("GET", "database/", None),
        "leer la conexión": ("GET", f"database/{conexion}", None),
        "listar reglas RLS": ("GET", "rowlevelsecurity/", None),
        "editar su regla RLS": ("PUT", f"rowlevelsecurity/{regla}", {"clause": "1=1"}),
        "borrar su regla RLS": ("DELETE", f"rowlevelsecurity/{regla}", None),
        "crear un gráfico": (
            "POST",
            "chart/",
            {
                "slice_name": "x",
                "datasource_id": citas,
                "datasource_type": "table",
                "viz_type": "table",
            },
        ),
    }
    for intento, (metodo, ruta, cuerpo) in prohibido.items():
        r = pedir(norte, metodo, ruta, **({"json": cuerpo} if cuerpo is not None else {}))
        assert r.status_code == 403, f"{intento}: {r.status_code} {r.text[:200]}"

    # Y nada cambió: la regla sigue igual.
    assert (
        filas_de(pedir(admin, "GET", f"rowlevelsecurity/{regla}"))["clause"]
        == "clinica_identificador = 'norte'"
    )


def test_ca7_la_cache_no_se_comparte_entre_cuentas(cuentas, ids):
    """CA7, E2-10. La misma consulta, pedida primero por el administrador y luego por cada clínica, sin forzar: cada
    cuenta recibe la suya. El RLS es parte de la llave de la caché, así que la de admin nunca le llega a una clínica.
    """
    citas = ids["citas_indicadores"]
    pregunta = (["clinica_identificador", "estado"], ["count"])

    def pedir_cacheado(cuenta, forzar=False):
        r = consulta(cuenta, citas, *pregunta, forzar=forzar)
        assert r.status_code == 200, r.text
        resultado = r.json()["result"][0]
        return {f["clinica_identificador"] for f in resultado["data"]}, resultado["is_cached"]

    admin = cuentas["admin"]
    pedir_cacheado(admin, forzar=True)  # deja la respuesta de admin en la caché
    todas, cacheado = pedir_cacheado(admin)
    assert cacheado and set(CLINICAS) <= todas
    for clinica in CLINICAS:
        assert pedir_cacheado(cuentas[clinica])[0] == {clinica}
        assert pedir_cacheado(cuentas[clinica]) == ({clinica}, True)  # la suya sí queda en caché


def filas_de(r, campo: str = "result"):
    assert r.status_code == 200, f"{r.status_code} {r.text[:300]}"
    return r.json()[campo]
