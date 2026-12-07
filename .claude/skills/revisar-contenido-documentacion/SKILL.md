---
name: revisar-contenido-documentacion
description: Revisa de forma crítica el contenido de cada .md (o de uno solo) para que tenga lo justo y lo necesario, sin abrumar ni quedarse corto, y agrega diagramas o tablas donde un texto largo explica un flujo. Usar cuando se pida "revisar la documentación", "este doc es muy largo o muy corto", "hacer más claro un .md", o después de ordenar-documentacion.
---

# Revisar el contenido de la documentación

Un documento sirve si su lector encuentra la respuesta que busca en menos de un minuto. Esta skill revisa el contenido
de los .md que existen; cuáles existen lo decide `ordenar-documentacion`.

## Principio: que no abrume

Cualquier persona, también alguien ajeno al curso, tiene que poder leerlo de corrido y entenderlo. Lo justo en
contenido: cada sección dice lo esencial en pocas líneas y enlaza el detalle; nada se explica dos veces. El detalle no
se borra: se **mueve** al documento de su tema, con los enlaces que apuntaban a él actualizados.

## El README principal: una portada, no un manual

El README es lo primero que se abre. Lleva **solo** estas secciones, en este orden:

1. **Nombre y descripción breve:** qué es el sistema y qué agrega cada etapa, en un párrafo corto o una lista.
2. **Levantar el sistema:** los 3 comandos y el requisito de memoria. El enunciado pide un README reproducible
   (`seguir-enunciado` [§7], [E2-11]): esto no se mueve.
3. **Estructura del repositorio:** el árbol de carpetas y, plegado (`<details>`), el mapa "si falla X, mirar Y".
4. **Enlaces importantes:** una tabla con las URL (frontend, APIs, Keycloak, Airflow, Superset), con qué cuenta se
   entra a cada una, los enunciados y dónde está qué prueba cubre cada requisito.
5. **Una sección por etapa** (OLTP, OLAP), con las mismas subsecciones:
   - **Documentación:** tabla "qué buscas → dónde está", con un enlace a cada .md del tema.
   - **Diagrama de arquitectura:** imagen o `mermaid`, con una o dos líneas de lectura.
   - **Recorrido completo de una cita:** el comando y un resumen de tres líneas; el paso a paso, en la guía.
   - Solo en la etapa OLAP: **requisitos de RAM** y una tabla con el límite y el uso medido de cada contenedor.
6. **Declaración de uso de IA:** completa, se queda en el README.

Lo que no está en esa lista va a otro documento, enlazado desde la tabla de Documentación de su etapa:

| Contenido | Dónde vive |
|---|---|
| Usuarios de prueba, reservar paso a paso, el script del recorrido, pruebas automáticas, rutas de la API, desarrollo del frontend | `docs/guia-etapa1.md` |
| Decisiones de arquitectura e invariantes de negocio (I1, I2, I5, migraciones, servicios, gateway, identidad, caché) | `docs/arquitectura-etapa1.md` |
| Versiones, puertos, cuentas y comandos de la Etapa 2 (DAG, datos, Spark SQL, pruebas, limpieza, persistencia) | `docs/etapa2/16-operacion.md` |

Señal de que el README volvió a crecer: una sección pasa de una pantalla, o tiene un bloque de comandos que no es el de
levantar ni el del recorrido. Se mueve a su documento y queda una línea con el enlace.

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
