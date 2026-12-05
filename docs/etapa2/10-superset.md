# Superset: dashboard, seguridad por clínica y caché (E2-9, E2-10, E2-11)

El dashboard **Indicadores de citas** se abre en http://localhost:8088/superset/dashboard/indicadores/. Todo lo que
contiene se crea solo al levantar la pila: no hay que hacer ningún clic en la interfaz.

## 1. Qué muestra

| Componente | Qué es |
|---|---|
| Cómo leer este tablero | Las fórmulas, qué significa "sin datos" y que la capa no es tiempo real |
| Última carga completada | Estado de la capa (`Disponible` o `En actualizacion`), cuándo terminó la última carga (UTC) y su lote |
| a) Citas por estado y mes | Barras apiladas por estado. REPROGRAMADA es una serie propia, separada de CANCELADA |
| b) Tasa de ausentismo (%) | Por mes y clínica |
| c) Tasa de cancelación (%) | Por mes y clínica |
| d) Anticipación promedio (horas) | Por mes y clínica |
| Indicadores por profesional | Tabla con los cuatro indicadores por mes, clínica, profesional y especialidad |
| Indicadores por servicio | Ídem, por servicio |

**Filtros:** clínica, mes de atención, profesional, servicio y especialidad. El periodo es el **mes de atención
programada en la hora local de la clínica**, el mismo criterio que la partición del hecho. Los filtros no aplican a
"Última carga completada".

**Los indicadores** son métricas del dataset `citas_indicadores`, en Spark SQL, con las fórmulas de
[04-conjunto-control.md](04-conjunto-control.md):

| Métrica | Expresión |
|---|---|
| Citas | `COUNT(*)` |
| Ausentismo (%) | `100.0 * SUM(es_ausente) / NULLIF(SUM(es_atendida) + SUM(es_ausente), 0)` |
| Cancelación (%) | `100.0 * SUM(es_cancelada) / NULLIF(SUM(es_reservada) + SUM(es_atendida) + SUM(es_ausente) + SUM(es_cancelada), 0)` |
| Anticipación promedio (h) | `AVG(CASE WHEN es_reprogramada = 0 THEN anticipacion_horas END)` |

**"Sin datos" no es 0 %.** `NULLIF(..., 0)` convierte un denominador cero en `NULL`, y el promedio de ningún valor
también es `NULL`. Por eso las tablas muestran **N/A** y los gráficos de barras no dibujan la barra. Un `0.00` es un
valor real: hubo citas, pero ninguna ausente o cancelada.

**Comprobado con el conjunto de control (2026-12-03).** Cargado en el warehouse, el dashboard muestra exactamente la
tabla 4.1 del doc 04: por ejemplo, C1 en noviembre da 33,33 %, 25,00 % y 96,00 h, y C3 en noviembre da N/A en los tres
indicadores. También coincide el desglose por profesional (tabla 4.4).

## 2. Cómo se crea solo (E2-11)

`superset-init` corre en cada `docker compose up`:

1. `superset db upgrade` y el usuario `admin` del `.env`, si no existe.
2. `superset init`: los roles y permisos base de Superset.
3. **Importa la exportación versionada** [`analitica/superset/exportacion/`](../../analitica/superset/exportacion/):
   la conexión al Thrift Server, los 2 datasets, los 7 gráficos y el dashboard. Son los archivos YAML que genera
   `superset export-dashboards`, no escritos a mano.
4. **Aplica la seguridad** con [`analitica/superset/seguridad.py`](../../analitica/superset/seguridad.py): roles,
   cuentas, reglas RLS y la cuenta de servicio (sección 4).

**El repositorio manda.** Un cambio hecho a mano en la interfaz se pisa en el siguiente `up`. Para cambiar el
dashboard:
1. Se edita en la interfaz con `admin`.
2. Se exporta con `docker compose exec superset superset export-dashboards -f /tmp/x.zip`.
3. Se descomprime sobre `exportacion/` y se commitea.

**Comprobado (2026-12-03):** con la base `superset` borrada (`DROP DATABASE`), un `docker compose up -d` recrea todo
lo anterior, y el dashboard se ve igual con `admin` y con una cuenta de clínica.

**Persistencia.** Los metadatos de Superset viven en la base `superset` de `db-analitica`, en el volumen
`datos_analitica_meta`, así que sobreviven a reinicios.

## 3. Los datasets

Superset consulta **dos datasets virtuales**, nunca las tablas base:

- **`citas_indicadores`** une `fact_cita` con `dim_clinica`, `dim_profesional` y `dim_servicio`.
  - Expone solo nombres, especialidad, mes, estado, las banderas y la anticipación: **ningún dato de pacientes**.
  - Termina con el **candado de publicación** ([05](05-publicacion-recuperacion.md), sección 4):
    ```sql
    CROSS JOIN (SELECT 1 AS capa FROM medicitas_dw.etl_ultima_carga
                HAVING count(*) = 1 AND max(estado_capa) = 'DISPONIBLE') disponible
    ```
  - Si `etl_ultima_carga` no tiene **exactamente una** fila `DISPONIBLE`, el dataset no devuelve nada. Eso incluye
    que esté en `PUBLICANDO`, que esté vacía o que tenga filas de más.
  - Usa `LEFT JOIN` con las dimensiones: una cita nunca desaparece de un indicador por una dimensión faltante (el ETL
    garantiza que no falte, contrato 2, sección 5).
- **`ultima_carga`**: `etl_ultima_carga`, sin candado, porque debe verse mientras la capa se actualiza. Se cruza con
  `dim_clinica` solo para que la misma regla RLS aplique también aquí.

**Comprobado:** con `estado_capa = 'PUBLICANDO'`, `citas_indicadores` devuelve 0 filas y la última carga dice
"En actualizacion"; con `DISPONIBLE`, todo vuelve.

## 4. Seguridad (E2-10)

| Cuenta | Rol | Qué puede |
|---|---|---|
| `admin` | Admin | Todo. Es del evaluador |
| `<clínica>-admin`, una por clínica: `san-rafael`, `del-valle` y `los-robles` (la semilla del OLTP, como en Keycloak), y `norte`, `sur` y `andina` (el conjunto de control) | `clinica_<clínica>` | Abrir el dashboard y usar sus filtros. Solo ve las filas de su clínica |
| `servicio-etl` | `servicio_etl` | Solo pedir el token CSRF e invalidar la caché. No puede ver datos |

Las contraseñas vienen del `.env`: `SUPERSET_ADMIN_PASSWORD`, `SUPERSET_CLINICAS_PASSWORD` y `SUPERSET_ETL_PASSWORD`.
El servidor de Superset no las recibe; solo `superset-init`.

**El rol de clínica es una lista cerrada de 10 permisos**, no una copia del rol Gamma de Superset (que tiene 80):
- Leer el dashboard y sus gráficos.
- El estado de los filtros.
- El menú.
- El token CSRF.
- Acceso a los 2 datasets.

Quedan fuera explorar (consultas libres), crear o editar gráficos, leer datasets o conexiones, leer las reglas RLS,
SQL Lab y exportar.

**RLS en todos los datasets.** Hay una regla por clínica, `clinica_identificador = '<clínica>'`, sobre
`citas_indicadores` y `ultima_carga`. Superset la agrega al `WHERE` de **toda** consulta de esa cuenta, sin importar
lo que pida la interfaz. El filtro de clínica del dashboard es solo comodidad; la autorización es la regla.

**`DASHBOARD_RBAC`:** el dashboard declara qué roles lo ven. Un dashboard nuevo no lo ve ninguna clínica, aunque
adivine su id.

**Comprobado por la API (2026-12-03), con `norte-admin`:**

| Intento | Resultado |
|---|---|
| Consultar el dataset | Solo filas de norte |
| Pedir `clinica_identificador IN ('sur')` | 0 filas |
| Inyectar `1=1 OR clinica_identificador = 'sur'` en el WHERE | Solo norte: la regla se agrega con AND |
| Listar datasets, conexiones o reglas RLS | 403 |
| Editar el dataset, crear un gráfico o usar SQL Lab | 403 |
| La misma consulta que `admin` ya dejó en caché | No recibe la de admin: genera la suya, filtrada (el RLS es parte de la llave de caché) |
| `servicio-etl` consulta datos | 403 |

La prueba automática es la de CA7, [test_seguridad.py](../../analitica/e2e/test_seguridad.py), en `pruebas-e2e`. Repite
estos intentos con `norte-admin`, `sur-admin` y `andina-admin`, y agrega tres: una métrica escrita a mano que cuenta las
citas de otra clínica (da 0), una subconsulta a la tabla base (400, "Custom SQL fields cannot contain sub-queries") y un
dataset físico sobre `fact_cita`, sin RLS, creado por `admin` (403 para la clínica).

**Los usuarios no llegan al warehouse por otro lado.** El Thrift Server y el metastore no tienen puerto hacia afuera
([09](09-entorno.md), sección 4). La conexión de Superset tiene `expose_in_sqllab = false` y no admite DML.

## 5. Caché

- **Dónde:** en archivos dentro del contenedor de Superset (`FileSystemCache`), sin servicio aparte. Reiniciar
  Superset la vacía, lo que nunca da un resultado viejo.
- **Cuándo se invalida:** al final de cada ejecución del DAG, la tarea `invalidar_cache`
  ([`cache_superset.py`](../../analitica/dags/cache_superset.py)) entra con `servicio-etl` y llama a
  `POST /api/v1/cachekey/invalidate` para los dos datasets. Va **después** de `publicar`: antes, la siguiente consulta
  guardaría otra vez lo viejo.
- **Red de seguridad:** todo resultado vence a los **10 minutos**. Si la invalidación fallara, lo más viejo que se
  podría ver es una carga completa anterior de hace 10 minutos.
- **Nunca un resultado parcial.** Durante una publicación, el candado (sección 3) hace que las consultas nuevas den 0
  filas, y lo que esté en caché es la carga completa anterior. Al terminar, se invalida.

**Dos detalles de Superset 4.1 que encontramos al probar:**
1. **La API invalida la caché general (`CACHE_CONFIG`), pero los resultados se guardan en la de datos
   (`DATA_CACHE_CONFIG`).** Con dos almacenes separados, invalidar respondía 201 y no borraba nada. Por eso
   [`superset_config.py`](../../analitica/superset/superset_config.py) usa un solo almacén para las dos, y
   `STORE_CACHE_KEYS_IN_METADATA_DB = True` para que la API sepa qué llaves borrar.
2. **La API busca cada dataset por base, catálogo, esquema y nombre.** Con el conector de Hive, el catálogo del dataset
   es `medicitas_dw`; sin él, tampoco borraba nada, y respondía 201 igual. Una prueba
   ([`test_cache_superset.py`](../../analitica/dags/tests/test_cache_superset.py)) compara lo que pide la tarea con los
   datasets de la exportación.

**Comprobado (2026-12-03):** una consulta queda en caché (`is_cached = true`). Después de `cache_superset.invalidar()`,
la misma consulta de los dos datasets vuelve a ir al warehouse (`is_cached = null`).

## 6. Limitaciones conocidas

- Los colores de cada estado los asigna Superset por orden de aparición: con datos distintos, ATENDIDA puede salir de
  otro color. Las leyendas siempre dicen qué es qué.
- Las tablas de desglose se ordenan por cantidad de citas. Se pueden reordenar con un clic en el encabezado.
- Las cuentas de clínica son fijas en `seguridad.py`. Una clínica nueva en el OLTP necesita su línea allí (y su
  cuenta) para tener acceso; mientras tanto, solo `admin` ve sus datos.
