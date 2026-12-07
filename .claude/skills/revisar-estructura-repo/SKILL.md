---
name: revisar-estructura-repo
description: Evalúa la distribución de carpetas del repositorio para que alguien ajeno al proyecto encuentre rápido dónde vive cada cosa y dónde buscar un error; propone movimientos con su costo y solo mueve lo aprobado, con todas las referencias actualizadas y las pruebas pasando. Usar cuando se pida "revisar la estructura", "ordenar carpetas", "dónde van los scripts" o antes de una entrega.
---

# Revisar la estructura de carpetas

La pregunta que guía todo: **si algo falla, ¿cuántos saltos necesita alguien nuevo para llegar al archivo culpable?**

## Principios (adaptados de la guía de estructura de proyectos de Next.js)

- **Carpetas de primer nivel por responsabilidad**, con nombres que digan qué hay adentro. Los archivos de la raíz son
  solo los puntos de entrada y la configuración global (`compose.yml`, `.env.example`, README, `CLAUDE.md`, los scripts
  que se corren a mano).
- **Colocación:** el código, sus pruebas y su configuración viven juntos dentro de su componente
  (`analitica/etl/etl/` y `analitica/etl/tests/`), no en una carpeta global de pruebas.
- **Una sola convención** de nombres por nivel. Si conviven dos estilos (por ejemplo `tests/` y `pruebas/`), es un
  hallazgo.
- **Lo privado se distingue de lo público:** ayudantes internos dentro de su componente, no sueltos en la raíz.
- **Agrupar sin cambiar rutas visibles:** si una carpeta tiene muchos hermanos, agrupar por tema antes que aplanar.

## 1. Mapa

Producir el árbol hasta el nivel 2 o 3 (sin `node_modules`, `dist`, `__pycache__`, `.git`) y, para cada carpeta, una
línea: qué hay y qué falla ahí. Con eso, armar la tabla **"si falla X, mirar Y"** (por ejemplo: "el DAG no aparece en
Airflow → `analitica/dags/`"; "un gráfico de Superset da otra cifra → `analitica/spark/consultas/` y
`analitica/superset/exportacion/`").

## 2. Hallazgos

Para cada problema: qué es, el ejemplo concreto, el movimiento propuesto y **su costo**. Un movimiento cuesta todas las
referencias que hay que actualizar; buscarlas con grep del nombre de la carpeta o archivo en:

- `compose.yml` (volúmenes, `build.context`, `command`), los `Dockerfile` (`COPY`);
- importaciones de Python y TS, `conftest.py` y rutas en las pruebas;
- los scripts de la raíz (`pruebas*.ps1`, `pruebas*.sh`, `scripts/oltp/recorrido.ps1`);
- README, `CLAUDE.md` (tabla de documentos y "Cómo se prueba") y los .md de `docs/`.

Los scripts de la raíz se evalúan aquí como un caso más: quedarse en la raíz (son lo que el evaluador corre primero) o
ir a una carpeta `scripts/` (si son muchos), con el costo de cada opción.

## 3. Proponer y esperar

Ordenar los hallazgos por beneficio ÷ costo. Si un movimiento toca compose o Dockerfiles, decirlo explícitamente: se
debe volver a levantar la pila y correr todas las pruebas. **No mover nada sin aprobación**; cerca de una entrega,
preferir los hallazgos que solo cambian documentación (por ejemplo, la tabla "si falla X, mirar Y" en el README).

## 4. Aplicar lo aprobado

1. `git mv` (conserva la historia del archivo y la autoría).
2. Actualizar todas las referencias encontradas en el paso 2; grep del nombre viejo debe dar cero resultados.
3. Correr todas las pruebas (`scripts/pruebas.ps1` y `scripts/olap/pruebas-e2e.ps1`) y levantar la pila principal con
   `docker compose up --build -d`.
4. Proponer un commit por movimiento: `refactor: mover <qué> a <dónde>`. La IA no commitea.
