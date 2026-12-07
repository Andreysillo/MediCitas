#!/usr/bin/env bash
# Pruebas de punta a punta de la Etapa 2 en una pila DESECHABLE:   bash scripts/olap/pruebas-e2e.sh
#
#   1. Detiene la pila principal, si está encendida (no caben dos en la memoria). Sus datos no se tocan.
#   2. Levanta otra copia completa, proyecto "medicitas-pruebas", con volúmenes propios: warehouse vacío, otro catálogo,
#      otro Superset. Puertos corridos 10000 (Airflow en 18090, Superset en 18088) por si algo queda encendido.
#   3. Corre las pruebas de analitica/e2e dentro de esa pila (servicio pruebas-e2e).
#   4. Borra la pila de pruebas con sus volúmenes y vuelve a encender la principal.
#
# Equivalente: scripts/olap/pruebas-e2e.ps1. Si cambia uno, hay que cambiar el otro.
#   --conservar    deja la pila de pruebas encendida para mirarla (http://localhost:18088); después:
#                  docker compose -p medicitas-pruebas down -v ; docker compose start
#   el resto de argumentos va a pytest, por ejemplo:  bash scripts/olap/pruebas-e2e.sh -k ca6

cd "$(dirname "$0")/../.."
# En Git Bash (Windows), sin esto /opt/analitica/e2e llega a Docker como C:/Program Files/Git/opt/analitica/e2e.
export MSYS_NO_PATHCONV=1
proyecto=medicitas-pruebas
conservar=no
if [ "${1:-}" = "--conservar" ]; then conservar=si; shift; fi
principal=$(docker compose ps -q)
resultado=1

terminar() {
    if [ "$conservar" = si ]; then
        echo "=== la pila de pruebas sigue encendida: docker compose -p $proyecto down -v ; docker compose start ==="
    else
        echo "=== borrando la pila de pruebas ==="
        docker compose -p "$proyecto" --profile e2e down -v --remove-orphans
        if [ -n "$principal" ]; then
            echo "=== encendiendo de nuevo la pila principal ==="
            docker compose start
        fi
    fi
    exit "$resultado"
}
trap terminar EXIT

if [ -n "$principal" ]; then
    echo "=== deteniendo la pila principal (sus datos se conservan) ==="
    docker compose stop
fi

# Solo para los comandos de la pila de pruebas: no cambian el .env ni la pila principal.
export PUERTO_WEB=18080 PUERTO_KEYCLOAK=18081 PUERTO_BD=15423 PUERTO_AIRFLOW=18090 PUERTO_SUPERSET=18088
export MEDICITAS_DAG_PROGRAMACION=ninguna

echo "=== levantando la pila de pruebas ($proyecto) ==="
if ! docker compose -p "$proyecto" up -d --build --wait --wait-timeout 900; then
    echo "la pila de pruebas no quedó sana: ver docker compose -p $proyecto ps" >&2
    exit 1
fi

pytest_e2e() {
    docker compose -p "$proyecto" --profile e2e run --rm -T -e MEDICITAS_PILA=pruebas pruebas-e2e \
        python -m pytest -p no:cacheprovider -q /opt/analitica/e2e "$@"
}

echo "=== pruebas de punta a punta ==="
pytest_e2e -m "not tras_reiniciar" "$@"
resultado=$?

# CA1 (test_reinicio.py): solo con la suite completa, porque la foto de antes la toma una prueba de la fase 1.
if [ "$resultado" -eq 0 ] && [ $# -eq 0 ]; then
    echo "=== CA1: reiniciando Spark (Thrift Server), Hive Metastore y Superset ==="
    # Sin registrar-warehouse ni superset-init (--no-deps): lo que haya después sale de lo persistido.
    docker compose -p "$proyecto" stop spark-thrift superset hive-metastore
    if ! docker compose -p "$proyecto" up -d --no-deps --no-recreate --wait --wait-timeout 600 \
            hive-metastore spark-thrift superset; then
        echo "los servicios no volvieron sanos tras el reinicio" >&2
        exit 1
    fi
    pytest_e2e -m tras_reiniciar
    resultado=$?
fi
