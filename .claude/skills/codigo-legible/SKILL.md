---
name: codigo-legible
description: Reparte en varias líneas el código que está apretado en una sola (JSX con muchos atributos, llamadas largas, cadenas de Spark, condiciones largas) para que se lea como una hoja, sin cambiar el comportamiento ni agregar o quitar comentarios. Usar cuando se pida "hacer legible", "partir líneas", "ordenar el formato" de un archivo o carpeta.
---

# Código legible

Objetivo: el mismo programa, más fácil de leer. Se cambia **solo la disposición**: saltos de línea, sangría y, en
React, sacar un manejador en línea a una constante con nombre. Nada más.

## Qué se cambia

- **Ancho máximo: 100 caracteres.**
- **JSX:** si un elemento tiene más de dos atributos, o uno de ellos es una función o un ternario, va un atributo por
  línea y el `>` en su propia línea. Un manejador en línea que hace más que llamar a una función se saca a una
  constante con nombre dentro del componente, justo antes del `return`:

  ```tsx
  // antes
  <button type="button" className="btn btn-icon" aria-label="Semana anterior" disabled={desde <= hoy()} onClick={() => setDesde(sumarDias(desde, -DIAS))}>

  // después
  const semanaAnterior = () => setDesde(sumarDias(desde, -DIAS));
  ...
  <button
    type="button"
    className="btn btn-icon"
    aria-label="Semana anterior"
    disabled={desde <= hoy()}
    onClick={semanaAnterior}
  >
  ```
- **Llamadas largas (Python y TS):** un argumento por línea, con la coma final, cerrando en su propia línea.
- **Cadenas de Spark o de métodos:** entre paréntesis, un `.metodo(...)` por línea.
- **Condiciones largas:** entre paréntesis, cortando antes de `and` / `or` / `&&` / `||`.
- **Cadenas de texto largas:** en Python, literales adyacentes (`"..." "..."`); en TS, sin cambiar el texto resultante.
- **SQL dentro de cadenas:** una cláusula por línea (`SELECT`, `FROM`, `WHERE`, `GROUP BY`).

## Qué NO se cambia

- Comentarios: ni se agregan ni se quitan. Se pueden partir en dos líneas si pasan del ancho, con las mismas palabras.
- Nombres, orden de las instrucciones, lógica, importaciones, textos visibles al usuario.
- Archivos generados o aplicados: `db/migrations/` (ya aplicadas), `analitica/superset/exportacion/`,
  `package-lock.json`, `dist/`, `node_modules/`.

## Procedimiento

1. Una carpeta por pasada (por ejemplo `frontend/src/vistas/` o `analitica/etl/etl/`). Partir del árbol limpio
   (`git status` sin cambios) para que la verificación compare contra `HEAD`.
2. Reformatear siguiendo las reglas de arriba.
3. Verificar que nada cambió de comportamiento:
   - Python: `python .claude/skills/codigo-legible/verificar.py`. Compara cada `.py` modificado con `HEAD`: mismo árbol
     sintáctico y mismas palabras en los comentarios. Si dice `CAMBIA EL CÓDIGO`, deshacer ese archivo y repetir.
   - Frontend: `npm run build` dentro de `frontend/` (incluye `tsc --noEmit`) y revisar `git diff` a ojo: solo saltos
     de línea y las constantes extraídas.
4. Correr las pruebas de esa carpeta (ver "Cómo se prueba" en `CLAUDE.md`).
5. Proponer un commit por carpeta: `refactor: líneas más cortas en <carpeta>, sin cambios de comportamiento`. La IA no
   commitea.
