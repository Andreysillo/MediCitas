# Contrato 1: lote crudo (E2-1, E2-3)

Es el formato que **produce la extracción** y **consume el ETL de Spark**. Mientras los dos respeten este documento,
cada lado se puede construir y probar por separado. Un cambio aquí se acuerda entre ambos y sube `esquema_version`.

Cómo se elige qué citas entran en cada lote está en [02-estrategia-corte.md](02-estrategia-corte.md).

## 1. Ubicación

Todo vive en el volumen persistente compartido, montado en `/data` en todos los contenedores:

```
/data/
  crudo/
    _tmp/                         lotes a medio escribir; nunca se leen
    lotes/
      L20261201T153000Z/          un lote listo
        citas.jsonl
        clinicas.jsonl
        profesionales.jsonl
        servicios.jsonl
        _MANIFEST.json            se escribe al final; sin él, la carpeta no es un lote
  control/
    extraccion_checkpoint.json    punto de control de la extracción
```

- `lote_id` = `L` + el corte en UTC con formato `yyyyMMdd'T'HHmmss'Z'`. Ordenar los nombres ordena los lotes por corte.
- Los lotes listos **no se modifican ni se borran**: se conservan para auditoría y reprocesamiento.

## 2. Formato

**JSON Lines**, un objeto por línea, UTF-8.

- Se puede abrir y revisar a mano, lo que ayuda a auditar un lote durante la defensa.
- La extracción lo escribe con la biblioteca estándar de Python, sin dependencias extra.
- Spark lo lee con un **esquema explícito** (E2-5): nada de inferencia.

Reglas comunes a todos los archivos:

- Los identificadores son UUID en texto, en minúscula.
- Las marcas de tiempo van en **UTC**, ISO 8601 con `Z` y microsegundos: `2026-12-01T15:30:00.123456Z`. La conversión
  a la hora local de cada clínica la hace el ETL, no la extracción.
- Un valor nulo se escribe `null`; la clave siempre está presente.
- La extracción **no valida ni corrige**: copia lo que el OLTP tiene. Validar y poner en cuarentena es trabajo del ETL.

## 3. Archivos

### `citas.jsonl`: las citas nuevas o modificadas en la ventana

| Campo | Tipo | Nulo | Origen |
|---|---|---|---|
| `cita_id` | string (uuid) | no | `cita.id` |
| `clinica_id` | string (uuid) | no | `cita.clinica_id` |
| `profesional_id` | string (uuid) | no | `cita.profesional_id` |
| `servicio_id` | string (uuid) | no | `cita.servicio_id` |
| `estado` | string | no | `RESERVADA`, `ATENDIDA`, `AUSENTE`, `CANCELADA` o `REPROGRAMADA` |
| `inicio` | timestamp UTC | no | `cita.inicio` |
| `fin` | timestamp UTC | no | `cita.fin` |
| `creada_en` | timestamp UTC | no | `cita.creada_en` |
| `cancelada_en` | timestamp UTC | sí | `cita.cancelada_en` |
| `actualizada_en` | timestamp UTC | no | `cita.actualizada_en` (migración 012) |
| `cita_origen_id` | string (uuid) | sí | `cita.cita_origen_id`: la cita que esta reprograma |
| `version` | integer | no | `cita.version` (migración 012) |

Se envía el **último estado confirmado** de cada cita, no sus estados intermedios.

Fuera del lote, a propósito: `paciente_id`, `motivo_cancelacion`, `creada_por`, `cancelada_por` y todo lo de
`paciente` y `nota_clinica`. Ningún indicador los usa, y E2-10 prohíbe copiar identificaciones, contactos y notas
clínicas a la capa analítica. La cuenta de extracción ni siquiera puede leerlos.

### `clinicas.jsonl`: instantánea completa

| Campo | Tipo | Nulo | Origen |
|---|---|---|---|
| `clinica_id` | string (uuid) | no | `clinica.id` |
| `nombre` | string | no | `clinica.nombre` |
| `identificador` | string | no | `clinica.identificador` |
| `zona_horaria` | string (IANA) | no | `clinica.zona_horaria`, por ejemplo `America/Costa_Rica` |

### `profesionales.jsonl`: instantánea completa

| Campo | Tipo | Nulo | Origen |
|---|---|---|---|
| `profesional_id` | string (uuid) | no | `profesional.id` |
| `clinica_id` | string (uuid) | no | `profesional.clinica_id` |
| `nombre` | string | no | `usuario.nombre`, unido por `profesional.usuario_id` |
| `especialidad` | string | no | `especialidad.nombre` |
| `activo` | boolean | no | `profesional.activo` |

### `servicios.jsonl`: instantánea completa

| Campo | Tipo | Nulo | Origen |
|---|---|---|---|
| `servicio_id` | string (uuid) | no | `servicio.id` |
| `clinica_id` | string (uuid) | no | `servicio.clinica_id` |
| `nombre` | string | no | `servicio.nombre` |
| `especialidad` | string | no | `especialidad.nombre` |
| `duracion_minutos` | integer | no | `servicio.duracion_minutos` |
| `activo` | boolean | no | `servicio.activo` |

Las dimensiones van completas en cada lote porque son pocas filas y no tienen marca de actualización. Así el ETL
siempre tiene su estado más reciente, sin otro mecanismo de detección de cambios.

## 4. Manifiesto y lote listo

`_MANIFEST.json`:

```json
{
  "lote_id": "L20261201T153000Z",
  "esquema_version": 1,
  "tipo": "INCREMENTAL",
  "ventana": {
    "desde": "2026-12-01T09:00:00.000000Z",
    "corte": "2026-12-01T15:30:00.123456Z"
  },
  "extraido_en": "2026-12-01T15:30:01.402311Z",
  "archivos": [
    { "nombre": "citas.jsonl",         "registros": 214, "sha256": "9f2c..." },
    { "nombre": "clinicas.jsonl",      "registros": 3,   "sha256": "a01b..." },
    { "nombre": "profesionales.jsonl", "registros": 18,  "sha256": "77de..." },
    { "nombre": "servicios.jsonl",     "registros": 12,  "sha256": "c4e9..." }
  ],
  "estado": "LISTO"
}
```

- `tipo` es `INICIAL` (sin `desde`, que va en `null`) o `INCREMENTAL`.
- `esquema_version` permite rechazar un lote con un formato que el ETL no conoce.

**Cómo se escribe un lote** (escritura incompleta = no es un lote):

1. Crear `/data/crudo/_tmp/<lote_id>/` y escribir los cuatro `.jsonl`, con `fsync` en cada uno.
2. Contar las líneas y calcular el SHA-256 de cada archivo ya escrito.
3. Escribir `_MANIFEST.json` con esos valores y `"estado": "LISTO"`, también con `fsync`.
4. Volver a leer los archivos desde el disco y comprobar que sus conteos y SHA-256 coinciden con el manifiesto: así se
   valida lo que quedó **persistido**, no lo que se tenía en memoria.
5. Renombrar `_tmp/<lote_id>/` a `lotes/<lote_id>/` y hacer `fsync` de la carpeta `lotes/`, para que el renombrado
   también sobreviva a un apagón. En el mismo sistema de archivos el renombrado es atómico: la carpeta aparece completa
   o no aparece. Por eso `_tmp/` y `lotes/` viven en el mismo volumen.
6. Avanzar el punto de control (estrategia de corte, sección 4).

Si ya existe `lotes/<lote_id>/` (dos extracciones con el corte en el mismo segundo), la extracción falla sin escribir
nada y el siguiente intento tendrá otro corte. Solo ocurre si se repite en menos de un segundo.

**Regla del consumidor.** El ETL solo acepta como listo un lote que:

- está en `lotes/` (nunca en `_tmp/`);
- tiene `_MANIFEST.json` con `"estado": "LISTO"` y una `esquema_version` conocida;
- tiene los cuatro archivos, cuyos conteos y SHA-256 coinciden con el manifiesto.

Si algo no coincide, el ETL no lo aplica y marca el fallo en su registro de ejecución: el DAG falla de forma visible,
no lo salta en silencio.

**Recuperación.** Al empezar, la extracción borra lo que haya en `_tmp/`, que solo puede ser un intento anterior
interrumpido, y repite la ventana desde el punto de control.
