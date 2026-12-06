---
name: seguir-enunciado
description: Responde qué exige, permite o evalúa el enunciado del proyecto MediCitas leyendo primero la memoria de reglas (reglas.md) y, si no alcanza, el enunciado mismo; nunca supone. Usar antes de cualquier decisión de diseño, al dudar si algo es obligatorio o está fuera de alcance, al revisar una entrega contra la rúbrica o cuando alguien diga "el profe pide...".
---

# Seguir el enunciado

La IA no recuerda el enunciado: lo lee. Esta skill guarda lo que exige el enunciado en `reglas.md` (al lado de este
archivo), una regla por línea y con su cita, para no inventar requisitos, pesos ni fechas.

## Fuentes, en este orden

1. `reglas.md`: la memoria. Leerla siempre primero.
2. `docs/enunciado-etapa2.md` (Etapa 2) o `docs/enunciado.md` (Etapa 1): el texto completo. Buscar con grep por el
   código (`E2-8`, `CA4`, `R5`, `RF12`) en vez de leerlo entero.
3. Las decisiones del grupo **no** son el enunciado: están en `CLAUDE.md` y en `docs/etapa2/`. Si se citan, decir que
   son decisión del grupo.

## Procedimiento

1. Buscar en `reglas.md` la regla que responde la pregunta.
2. Si está, responder citando el código (`[E2-8]`, `[CA4]`, `[R9]`, `[§7]`). Si la pregunta es fina (un número, una
   excepción, una palabra exacta), confirmar en el texto del enunciado antes de responder.
3. Si no está, buscarla en el enunciado. Si aparece, responder con la cita **y agregarla a `reglas.md`** en su sección,
   con el mismo formato.
4. Si el enunciado no lo dice, responder literalmente "el enunciado no lo dice" y separar lo que sí dice de lo que sería
   una decisión del grupo. No rellenar el hueco con una suposición.

## Reglas de la memoria

- Una regla por línea: `- [código] lo que exige, en palabras del enunciado`. Sin interpretación; las interpretaciones
  van marcadas `(decisión del grupo, ver docs/etapa2/NN)`.
- Nada de datos institucionales ni personales (docente, universidad, plataformas de entrega): el repositorio es público.
- Si el enunciado cambia (aviso del curso), se cambia primero `docs/enunciado-etapa2.md` y luego la regla, en el mismo
  commit (`docs:`).
