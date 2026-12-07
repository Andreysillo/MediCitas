# Etapa 1: cómo levantarla, usarla y probarla

Lo que el [README](../../README.md) resume en un comando, en detalle.

## Levantar el sistema

Requisito: Docker Desktop (o Docker con Compose) **encendido**.

```bash
cp .env.example .env          # la primera vez; después, cambiar las contraseñas
docker compose up -d --build  # construye y levanta todo; la primera vez tarda unos minutos
docker compose ps             # todo "healthy"; "migraciones" en "Exited (0)"
```

Cuando termine, el sistema está en **http://localhost:8080**.

Si ya tenías un `.env` de antes, compáralo con `.env.example`: cada variable nueva que falte detiene el compose con un
mensaje `falta X en .env`. Las últimas en agregarse son las de la Etapa 2 (bloque "Etapa 2" del `.env.example`); antes,
`AGENDA_DB_PASSWORD`, `PLATAFORMA_DB_PASSWORD` y `AUDITORIA_DB_PASSWORD` (migración 011). Con una base que ya existía,
`up` aplica solo las migraciones nuevas y conserva los datos.

| Contenedor | Qué hace |
|---|---|
| `db` | PostgreSQL 16. Publicado solo en el equipo local, `127.0.0.1:${PUERTO_BD}` (5423), para pgAdmin o psql |
| `migraciones` | Aplica el esquema y la semilla nuevos, habilita los roles de cada servicio, y termina ([db/](../../db/README.md)) |
| `keycloak` | Proveedor de identidad (RF17). Importa `keycloak/realm-export.json` al arrancar: nada se configura a mano |
| `redis` | Caché de la disponibilidad (RF7). Sin disco y sin puerto publicado: si se apaga, agenda sigue desde la base |
| `agenda`, `plataforma`, `auditoria` | Las tres APIs ([servicios/](../../servicios/README.md)). Cada una entra a la base con su propio rol |
| `web` | El frontend compilado y el gateway hacia las APIs y Keycloak, en http://localhost:8080 |

Comandos útiles:

- `docker compose logs -f agenda`: logs en JSON de un servicio.
- `docker compose down`: apaga todo y conserva los datos. `down -v`: también borra la base.
- `docker compose --profile herramientas up -d`: agrega pgAdmin en http://localhost:5050.
## Probar el sistema

**El frontend (http://localhost:8080) es una demostración con datos en memoria: no llama a las APIs.** Sirve para ver
las pantallas y los permisos por rol ("Probar la demo" y elegir un usuario), pero lo que se haga ahí no llega a la base
y se pierde al recargar. Ver [Desarrollo del frontend](#desarrollo-del-frontend).

**El sistema real se prueba contra las APIs**, con un token de Keycloak, igual que lo haría un cliente.

### Usuarios de prueba

Los 18 usuarios son los mismos de la semilla de la base (su `id` en Keycloak es igual al `keycloak_sub` que ya trae
`db/seed/001_catalogos.sql`), todos con la contraseña **`medicitas123`**. Por ejemplo:

| Usuario (Keycloak) | Rol | Clínica |
|---|---|---|
| `plataforma` | ADM_PLATAFORMA | — |
| `san-rafael-admin` | ADM_CLINICA | Clínica San Rafael |
| `san-rafael-recepcion` | RECEPCION | Clínica San Rafael |
| `san-rafael-laura-mendez` | PROFESIONAL | Clínica San Rafael |

(y lo mismo para `del-valle-*` y `los-robles-*`; la lista completa está en
[keycloak/realm-export.json](../../keycloak/realm-export.json)). Consola de administración de Keycloak:
http://localhost:8080/auth/admin (usuario y contraseña de `KEYCLOAK_ADMIN*` en `.env`; no son credenciales de la aplicación).

### Reservar una cita paso a paso

Los comandos son de bash (en Windows, Git Bash) y necesitan `jq`.

```bash
# 1. Token de un usuario de prueba
TOKEN=$(curl -s http://localhost:8080/auth/realms/medicitas/protocol/openid-connect/token   -d grant_type=password -d client_id=medicitas-api   -d username=san-rafael-recepcion -d password=medicitas123 | jq -r .access_token)

# 2. Catálogo: un servicio y un profesional que lo atienda
curl -s http://localhost:8080/api/plataforma/servicios      -H "Authorization: Bearer $TOKEN"
curl -s http://localhost:8080/api/plataforma/profesionales  -H "Authorization: Bearer $TOKEN"

# 3. Espacios libres (RF7) y reserva (RF9), con un paciente de GET /api/plataforma/pacientes
curl -s "http://localhost:8080/api/agenda/profesionales/<profesional_id>/disponibilidad?servicio_id=<servicio_id>&fecha=2026-11-20"   -H "Authorization: Bearer $TOKEN"
curl -s -X POST http://localhost:8080/api/agenda/citas -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json"   -d '{"paciente_id":"<paciente_id>","profesional_id":"<profesional_id>","servicio_id":"<servicio_id>","inicio":"<un espacio del paso 3>"}'
```

Sin token, cualquier ruta responde 401. Con `san-rafael-recepcion`, `/api/auditoria/bitacora` responde 403: la bitácora es solo
del administrador de la clínica. (`grant_type=password` es cómodo para pruebas; el login real del frontend sería
*authorization code* + PKCE con el *client* `medicitas-web`, que el realm ya trae configurado.)

### Recorrido completo de una cita (script)

Con el sistema levantado, un script hace el recorrido de una cita contra la API real, mostrando cada paso con su código HTTP:

```powershell
.\scripts\oltp\recorrido.ps1            # PowerShell (Windows)
.\scripts\oltp\recorrido.ps1 -Pausar    # espera un Enter entre pasos, para explicarlo en vivo
```

Reserva (RF9), el mismo espacio otra vez (409, I1), que el espacio reservado ya no se ofrece (I8), que no se puede dar el
desenlace antes de la hora (422), reprogramar (RF10), cancelar (RF11), cancelar una cancelada (409, RF13) y, sobre una cita
pasada, el desenlace atendida (RF12) y su repetición (409). Termina con error si algún paso no devuelve lo esperado.

Cada corrida deja citas canceladas y consume una cita pasada de la semilla. Esas citas pasadas aún reservadas solo existen
cuando la base tiene unos días: en una base recién creada el último paso se omite con un aviso. `docker compose down -v`
devuelve todo al estado inicial.

### Pruebas automáticas

**Un solo comando corre todas las pruebas** (unitarias y de integración de los tres servicios), contra la misma base real:

```bash
bash scripts/pruebas.sh     # Linux, macOS o Git Bash
```

```powershell
.\scripts\pruebas.ps1       # PowerShell (Windows)
```

En Windows no uses `bash` desde PowerShell: abre el bash de WSL, que no tiene Docker. Usa `.\scripts\pruebas.ps1`, o ejecuta
`scripts/pruebas.sh` desde Git Bash. Si PowerShell bloquea el script, corre
`powershell -ExecutionPolicy Bypass -File .\scripts\pruebas.ps1`.

No hay que preparar datos: las pruebas arman los suyos. Si un servicio falla, igual se corren los demás y el script termina
con error; si pasan los tres, termina bien (tarda un par de minutos la primera vez, porque construye las imágenes).

Para correr un solo servicio:

```bash
docker compose --profile pruebas run --rm pruebas-agenda        # o pruebas-plataforma, pruebas-auditoria
```

Qué prueba cubre cada requisito funcional e invariante: [docs/oltp/informe-pruebas.md](informe-pruebas.md). Cómo se organizan
las pruebas y cuál escribir: [servicios/README.md](../../servicios/README.md#pruebas).
## Rutas de la API

**Rutas de las API documentadas: [docs/oltp/api.md](api.md)**, con cada ruta, su cuerpo, sus roles y sus errores.
La referencia interactiva, generada desde el código, está en cada servicio:

| Servicio | Prefijo (por el gateway) | Referencia interactiva | Qué cubre |
|---|---|---|---|
| Agenda | `/api/agenda` | http://localhost:8080/api/agenda/docs | Horarios, bloqueos, disponibilidad y citas (RF5 a RF13, RF20) |
| Plataforma | `/api/plataforma` | http://localhost:8080/api/plataforma/docs | Clínicas, usuarios, catálogo, pacientes y notas (RF1 a RF4, RF14 a RF16) |
| Auditoría | `/api/auditoria` | http://localhost:8080/api/auditoria/docs | Bitácora y reportes (RF19, RF21) |

## Desarrollo del frontend

> El frontend todavía usa datos de prueba en memoria; cada función de `frontend/src/api/` se cambiará por un
> `fetch` a `/api/<servicio>/...`.

Requisito: Node.js 22 o superior.

```bash
cd frontend
npm install      # solo la primera vez o cuando cambie package.json
npm run dev      # abre http://localhost:5173
```

- La raíz (`#/`) es la landing promocional (producto ficticio). El logo de la barra lateral regresa a ella.
- **"Probar la demo"** abre el ingreso: se elige rol, clínica y usuario de prueba. Dentro solo aparece lo que ese rol puede ver, como pasará luego con el token de Keycloak. **"Cambiar de rol"** vuelve a esa pantalla y **"Salir"** regresa a la landing.
- Los cambios hechos en la página viven en memoria: al recargar vuelven los datos de prueba.
- `npm run build` verifica los tipos y compila. Conviene correrlo antes de hacer commit.
