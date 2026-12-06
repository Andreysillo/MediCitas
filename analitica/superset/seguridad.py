"""Roles, cuentas y reglas RLS de Superset (E2-10; docs/etapa2/10-superset.md, sección 4). Lo corre superset-init después
de importar el dashboard, en cada `docker compose up`: es idempotente (crea lo que falta y deja lo demás igual que aquí).

- Un rol por clínica, `clinica_<identificador>`, con lo MÍNIMO para ver el dashboard: sin SQL Lab, sin explorar, sin
  editar ni leer datasets, conexiones o reglas RLS.
- Una regla RLS por clínica sobre TODOS los datasets expuestos: `clinica_identificador = '<identificador>'`.
- Una cuenta de prueba por clínica, `<identificador>-admin` (como los administradores de clínica de Keycloak), con la
  contraseña de SUPERSET_CLINICAS_PASSWORD.
- La cuenta de servicio `servicio-etl`: lo único que puede hacer es invalidar la caché (la usa el DAG al publicar).
- El dashboard solo lo ven los roles de clínica (DASHBOARD_RBAC) y el administrador.

Uso (dentro del contenedor de Superset):  python /app/medicitas/seguridad.py
"""

import os
import sys

from superset.app import create_app

# Las clínicas de la semilla del OLTP (los mismos identificadores que los admins de Keycloak) y las del conjunto de
# control (docs/etapa2/04-conjunto-control.md).
CLINICAS = ["san-rafael", "del-valle", "los-robles", "norte", "sur", "andina"]
DATASETS = ["citas_indicadores", "ultima_carga"]
DASHBOARD = "indicadores"

# Lo mínimo para abrir el dashboard y usar sus filtros. Deliberadamente fuera: can_explore y can_read|Explore (consultas
# libres sobre el dataset), todo can_write salvo el estado de los filtros, can_read|Dataset y can_read|Database
# (verían el SQL y la conexión), can_read|RowLevelSecurity, SQL Lab, exportar CSV y ver la consulta de un gráfico.
PERMISOS_CLINICA = [
    ("can_read", "Dashboard"),
    ("can_read", "Chart"),
    ("can_dashboard", "Superset"),
    ("can_read", "DashboardFilterStateRestApi"),
    ("can_write", "DashboardFilterStateRestApi"),
    ("can_log", "Superset"),
    ("can_get", "MenuApi"),
    ("menu_access", "Dashboards"),
    ("can_userinfo", "UserDBModelView"),
    # El token CSRF: la interfaz lo pide para guardar el estado de los filtros. Sin él, además, una escritura prohibida
    # se rechazaría por CSRF (400) y no por permisos (403), y las pruebas no demostrarían nada.
    ("can_read", "SecurityRestApi"),
]
# El DAG pide un token CSRF (can_read|SecurityRestApi) y llama a /api/v1/cachekey/invalidate.
PERMISOS_ETL = [("can_read", "SecurityRestApi"), ("can_invalidate", "CacheRestApi")]


def _rol(sm, nombre, permisos):
    """Crea el rol si falta y deja EXACTAMENTE estos permisos (quita los que sobren)."""
    rol = sm.find_role(nombre) or sm.add_role(nombre)
    vistas = []
    for permiso, vista in permisos:
        pv = sm.find_permission_view_menu(permiso, vista)
        if pv is None:
            sys.exit(
                f"no existe el permiso {permiso} sobre {vista}: ¿cambió la versión de Superset?"
            )
        vistas.append(pv)
    rol.permissions = vistas
    return rol


def _cuenta(sm, usuario, nombre, apellido, rol, clave):
    cuenta = sm.find_user(username=usuario)
    if cuenta is None:
        sm.add_user(usuario, nombre, apellido, f"{usuario}@medicitas.dev", [rol], password=clave)
    else:
        cuenta.roles = [rol]
        cuenta.active = True
        sm.reset_password(cuenta.id, clave)


def main() -> None:
    clave_clinicas = os.environ["SUPERSET_CLINICAS_PASSWORD"]
    clave_etl = os.environ["SUPERSET_ETL_PASSWORD"]

    app = create_app()
    with app.app_context():
        from superset import db, security_manager as sm
        from superset.connectors.sqla.models import RowLevelSecurityFilter, SqlaTable
        from superset.models.dashboard import Dashboard
        from superset.utils.core import RowLevelSecurityFilterType

        datasets = db.session.query(SqlaTable).filter(SqlaTable.table_name.in_(DATASETS)).all()
        if sorted(d.table_name for d in datasets) != sorted(DATASETS):
            sys.exit(f"faltan datasets: se esperaban {DATASETS}; ¿se importó la exportación?")
        tablero = db.session.query(Dashboard).filter_by(slug=DASHBOARD).one()

        # Acceso a los datos: solo estos dos datasets, nunca la conexión entera ni el esquema.
        acceso = [sm.add_permission_view_menu("datasource_access", d.perm) for d in datasets]

        roles = []
        for clinica in CLINICAS:
            rol = _rol(sm, f"clinica_{clinica}", PERMISOS_CLINICA)
            rol.permissions = rol.permissions + acceso
            roles.append(rol)

            regla = (
                db.session.query(RowLevelSecurityFilter)
                .filter_by(name=f"clinica {clinica}")
                .one_or_none()
            )
            if regla is None:
                regla = RowLevelSecurityFilter(name=f"clinica {clinica}")
                db.session.add(regla)
            regla.filter_type = RowLevelSecurityFilterType.REGULAR
            regla.clause = f"clinica_identificador = '{clinica}'"
            regla.description = f"La cuenta de {clinica} solo ve las filas de {clinica}."
            regla.tables = datasets
            regla.roles = [rol]

            _cuenta(sm, f"{clinica}-admin", clinica, "Administración", rol, clave_clinicas)

        _cuenta(
            sm, "servicio-etl", "Servicio", "ETL", _rol(sm, "servicio_etl", PERMISOS_ETL), clave_etl
        )

        tablero.roles = roles
        db.session.commit()
        print(
            f"seguridad lista: {len(roles)} clínicas, reglas RLS en {len(datasets)} datasets, cuenta servicio-etl"
        )


if __name__ == "__main__":
    main()
