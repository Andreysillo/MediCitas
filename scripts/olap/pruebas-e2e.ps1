# Pruebas de punta a punta de la Etapa 2 en una pila DESECHABLE, en PowerShell:   .\scripts\olap\pruebas-e2e.ps1
# (si PowerShell bloquea el script:   powershell -ExecutionPolicy Bypass -File .\scripts\olap\pruebas-e2e.ps1)
#
#   1. Detiene la pila principal, si esta encendida (no caben dos en la memoria). Sus datos no se tocan.
#   2. Levanta otra copia completa, proyecto "medicitas-pruebas", con volumenes propios: warehouse vacio, otro catalogo,
#      otro Superset. Puertos corridos 10000 (Airflow en 18090, Superset en 18088) por si algo queda encendido.
#   3. Corre las pruebas de analitica/e2e dentro de esa pila (servicio pruebas-e2e).
#   4. Borra la pila de pruebas con sus volumenes y vuelve a encender la principal.
#
# Equivalente: scripts/olap/pruebas-e2e.sh. Si cambia uno, hay que cambiar el otro.
#   -Conservar     deja la pila de pruebas encendida para mirarla (http://localhost:18088); despues:
#                  docker compose -p medicitas-pruebas down -v ; docker compose start
#   el resto de argumentos va a pytest, por ejemplo:  .\scripts\olap\pruebas-e2e.ps1 -k ca6

param([switch]$Conservar, [Parameter(ValueFromRemainingArguments = $true)][string[]]$Pytest)

Set-Location (Split-Path (Split-Path $PSScriptRoot))
$proyecto = 'medicitas-pruebas'
$principal = docker compose ps -q
$variables = @{ PUERTO_WEB = '18080'; PUERTO_KEYCLOAK = '18081'; PUERTO_BD = '15423'; PUERTO_AIRFLOW = '18090';
                PUERTO_SUPERSET = '18088'; MEDICITAS_DAG_PROGRAMACION = 'ninguna' }
$resultado = 1
try {
    if ($principal) {
        Write-Host '=== deteniendo la pila principal (sus datos se conservan) ==='
        docker compose stop
    }
    foreach ($v in $variables.GetEnumerator()) { Set-Item "env:$($v.Key)" $v.Value }

    Write-Host "=== levantando la pila de pruebas ($proyecto) ==="
    docker compose -p $proyecto up -d --build --wait --wait-timeout 900
    if ($LASTEXITCODE -ne 0) { throw 'la pila de pruebas no quedo sana: ver docker compose -p medicitas-pruebas ps' }

    Write-Host '=== pruebas de punta a punta ==='
    docker compose -p $proyecto --profile e2e run --rm -T -e MEDICITAS_PILA=pruebas pruebas-e2e `
        python -m pytest -p no:cacheprovider -q /opt/analitica/e2e -m 'not tras_reiniciar' @Pytest
    $resultado = $LASTEXITCODE

    # CA1 (test_reinicio.py): solo con la suite completa, porque la foto de antes la toma una prueba de la fase 1.
    if ($resultado -eq 0 -and -not $Pytest) {
        Write-Host '=== CA1: reiniciando Spark (Thrift Server), Hive Metastore y Superset ==='
        # Sin registrar-warehouse ni superset-init (--no-deps): lo que haya despues sale de lo persistido.
        docker compose -p $proyecto stop spark-thrift superset hive-metastore
        docker compose -p $proyecto up -d --no-deps --no-recreate --wait --wait-timeout 600 hive-metastore spark-thrift superset
        if ($LASTEXITCODE -ne 0) { throw 'los servicios no volvieron sanos tras el reinicio' }
        docker compose -p $proyecto --profile e2e run --rm -T -e MEDICITAS_PILA=pruebas pruebas-e2e `
            python -m pytest -p no:cacheprovider -q /opt/analitica/e2e -m tras_reiniciar
        $resultado = $LASTEXITCODE
    }
}
finally {
    if ($Conservar) {
        Write-Host "=== la pila de pruebas sigue encendida: docker compose -p $proyecto down -v ; docker compose start ==="
    }
    else {
        Write-Host '=== borrando la pila de pruebas ==='
        docker compose -p $proyecto --profile e2e down -v --remove-orphans
    }
    foreach ($v in $variables.Keys) { Remove-Item "env:$v" -ErrorAction SilentlyContinue }
    if ($principal -and -not $Conservar) {
        Write-Host '=== encendiendo de nuevo la pila principal ==='
        docker compose start
    }
}
exit $resultado
