---
name: revisar-contenido-documentacion
description: Revisa de forma crítica el contenido de cada .md (o de uno solo) para que tenga lo justo y lo necesario, sin abrumar ni quedarse corto, y agrega diagramas o tablas donde un texto largo explica un flujo. Usar cuando se pida "revisar la documentación", "este doc es muy largo o muy corto", "hacer más claro un .md", o después de ordenar-documentacion.
---

# Revisar el contenido de la documentación

Un documento sirve si su lector encuentra la respuesta que busca en menos de un minuto. Esta skill revisa el contenido
de los .md que existen; cuáles existen lo decide `ordenar-documentacion`.

## Para cada documento

1. **Lector y pregunta.** Escribir en una línea para quién es (evaluador, integrante nuevo, quien opera la pila) y qué
   pregunta responde. Si no se puede decir en una línea, el documento mezcla dos temas: proponer partirlo o mover una
   parte.
2. **Comparar con la realidad.** Cada comando, ruta, número o nombre de tabla que mencione se verifica contra el código
   actual (grep o leer el archivo). Lo que no coincide es un error, no un estilo.
3. **Qué sobra:**
   - lo que ya está dicho en otro documento: dejar una línea con el enlace;
   - historia del proceso ("primero probamos X") que no cambia una decisión;
   - explicaciones de herramientas que su documentación oficial ya cubre;
   - listas largas que nadie va a leer completas (resumir y enlazar al código o al archivo de datos).
4. **Qué falta:**
   - el **porqué** de cada decisión y la alternativa descartada (la defensa los pide, ver `seguir-enunciado` [§8]);
   - cómo comprobar lo que el documento afirma (comando o prueba que lo demuestra);
   - los límites conocidos.
5. **Recursos visuales, solo donde ahorran lectura:**
   - un flujo o una secuencia de pasos entre componentes → diagrama `mermaid` (`flowchart` o `sequenceDiagram`);
   - comparaciones, opciones o valores por caso → tabla;
   - un estado que cambia → `stateDiagram-v2`.
   Un diagrama reemplaza el párrafo que explica lo mismo, no se agrega al lado.
6. **Forma:** el primer párrafo dice qué es el documento y para quién; secciones con títulos que sean respuestas
   ("Cómo se evita un duplicado"), no rótulos ("Detalles"); ejemplos concretos del proyecto (un lote, una cita) en vez
   de genéricos.

## Entrega

- Por documento: veredicto (**excesivo**, **justo** o **breve**), lo que se corta, lo que se agrega y el borrador del
  diagrama si hace falta. Esperar aprobación antes de editar.
- Al editar, no cambiar decisiones de diseño: si el documento y el código no coinciden, se avisa y se decide en
  conjunto cuál se corrige (regla del `CLAUDE.md`: se cambia el documento primero y se avisa al otro integrante).
- Proponer un commit `docs:` por documento. La IA no commitea.
