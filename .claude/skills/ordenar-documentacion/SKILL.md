---
name: ordenar-documentacion
description: Hace inventario de todos los .md del repositorio y propone cuáles se quedan, cuáles se combinan y cuáles se borran, para que no sobren documentos; aplica solo lo aprobado y deja todos los enlaces funcionando. Usar cuando se pida "ordenar la documentación", "hay demasiados .md", "combinar docs" o antes de una entrega.
---

# Ordenar la documentación

Esta skill decide **qué archivos** existen. El contenido de cada uno lo revisa la skill `revisar-contenido-documentacion`
(correrla después).

## 1. Inventario

Listar cada `.md` versionado (`git ls-files '*.md'`) en una tabla:

| Archivo | Líneas | Para quién | Qué pregunta responde | Quién lo enlaza |
|---|---|---|---|---|

"Quién lo enlaza" sale de un grep del **nombre del archivo y de su número** en todo el repo, no solo en los .md: el
código cita documentos en sus comentarios (`docs/etapa2/04`, `06-dag.md, sección 4`), igual que `CLAUDE.md` y el README.

## 2. Clasificar

- **Se queda, intocable:** `README.md`, `CLAUDE.md`, los enunciados (`docs/enunciado*.md`) y todo lo que el enunciado
  exige como documento (ver la skill `seguir-enunciado`, regla [§7]: matriz requisito–prueba–evidencia, informe de
  rendimiento, modelo dimensional, etc.).
- **Combinar:** dos documentos que responden la misma pregunta para el mismo lector, o uno tan corto que no se sostiene
  solo (menos de ~30 líneas útiles) y tiene un hogar natural en otro.
- **Borrar:** contenido obsoleto (lo contradice el código actual) o duplicado palabra por palabra en otro lado.
- **Ante la duda, se queda.** Borrar un documento que el evaluador busca cuesta más que uno de sobra.

## 3. Proponer y esperar

Mostrar la tabla con la decisión de cada archivo y, para cada cambio, el destino del contenido y los enlaces que hay
que actualizar. **No mover ni borrar nada sin aprobación**: las decisiones de diseño del proyecto se toman en conjunto.

## 4. Aplicar lo aprobado

1. Al combinar, mover el contenido (no resumirlo) y dejar en el destino una sección con el título del documento viejo.
2. Actualizar cada referencia encontrada en el inventario: enlaces Markdown, comentarios del código, la tabla de
   documentos de `CLAUDE.md` y el README. Si cambia la numeración de `docs/etapa2/`, actualizar también los
   comentarios que citan "doc NN".
3. Comprobar que no quedó ningún enlace roto: grep del nombre viejo en todo el repo debe dar cero resultados, y cada
   enlace `](ruta.md)` de los .md tocados debe apuntar a un archivo existente.
4. Proponer un commit `docs:` por tema (por ejemplo, uno por combinación). La IA no commitea.
