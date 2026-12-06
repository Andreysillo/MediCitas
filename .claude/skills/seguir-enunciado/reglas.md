# Reglas del enunciado de la Etapa 2 (memoria)

Extraídas de `docs/enunciado-etapa2.md`. Cada línea cita su código. Si algo no está aquí, se busca allá; si tampoco
está allá, el enunciado no lo dice.

## Alcance y arquitectura [§2]

- [§1] Pregunta de la defensa: si un registro se procesa dos veces o una ejecución falla y se repite, ¿los indicadores
  siguen correctos? ¿Cómo se demuestra?
- [§1] Identificar la versión de la Etapa 1 con un tag o commit y documentar los cambios. Reservas, transacciones,
  Keycloak, aislamiento y Redis deben seguir operando; una regresión se evalúa.
- [§2] Recorrido mínimo: OLTP → extracción por lotes (corte + punto de control) → crudos + manifiestos → Spark
  (validación + cuarentena) → Parquet en Hive Metastore persistente → Spark Thrift Server (Spark SQL) → Superset
  (4 indicadores, roles + RLS). Airflow coordina.
- [§2] Todo local con Docker Compose, Spark en modo local, volumen persistente compartido (mismas rutas en todos los
  contenedores que leen o escriben el warehouse). Sin clúster ni nube.
- [§2] La extracción usa una cuenta de permisos mínimos.
- [§2] Superset consulta Spark SQL por el Thrift Server; nunca el OLTP ni el Postgres de metadatos. Sin motor Hive
  independiente.
- [§2] Transformaciones en PySpark. Postgres puede guardar metadatos, no reemplaza los archivos del warehouse.
- [§2] Fuera de alcance: Kafka, Neo4j, outbox, MongoDB, Kubernetes, Terraform, LocalStack, MinIO, sharding, réplicas,
  sagas, Hive independiente, HDFS, YARN, Hive ACID, Structured Streaming, observabilidad completa, plan de desastres,
  frontend nuevo, ML. Ampliaciones voluntarias no dan puntos.

## Requisitos E2 [§3]

- [E2-1] Esquema de extracción documentado: clínica, cita, atributos analíticos, fechas, estado y versión monotónica.
  Se permite agregar al OLTP versión + marca de actualización en la misma transacción. Sin borrado físico de citas.
- [E2-1] Solo se analiza el último estado confirmado de cada cita.
- [E2-2] Detectar nuevas y modificadas desde la última extracción correcta; documentar ventana, desempates y
  transacciones concurrentes. No basta el máximo id. Con marcas temporales, justificar cómo no hay huecos por empates
  o confirmaciones tardías. Se permite pausar brevemente las escrituras.
- [E2-2] El punto de control avanza solo después de persistir y validar el lote. La aplicación al warehouse tiene su
  propio estado.
- [E2-3] Cada lote crudo lleva id, ventana o corte, esquema, cantidad y estado de finalización. Uno incompleto no está
  listo. Se conservan para auditoría. Relecturas sí, pérdidas silenciosas no.
- [E2-4] Carga histórica + incremental con punto de corte documentado, sin huecos, resolviendo los registros que caen
  en ambas. El incremental no puede borrar y recargar todo.
- [E2-5] Esquema explícito, validar campos, normalizar fechas y zonas, deduplicar **entre ejecuciones**, integrar con
  dimensiones. Una versión vieja no revierte una nueva. Rechazados guardados con motivo. Nada de pandas ni bucles
  Python para el trabajo principal.
- [E2-6] Un DAG con tareas distinguibles (extracción, transformación, validación, carga), dependencias, reintentos,
  parámetros de lote o periodo; ejecución programada y manual; reprocesar sin editar código; fallas visibles; sin
  ejecuciones solapadas; registrar leídas, válidas, rechazadas, aplicadas, tiempos y estado.
- [E2-7] Estrella con hecho = snapshot acumulativo por cita (no por versión). Dimensiones fecha, clínica, profesional,
  servicio; claves sustitutas; correspondencia con claves de origen. Registradas en Hive Metastore, consultables en
  una sesión nueva. El ETL valida unicidad, obligatorios y referencias. Partición justificada (p. ej. mes de atención).
  Documentar la política para dimensiones aún no disponibles.
- [E2-8] Repetir un registro o lote no agrega citas; una cita nunca es dos hechos. Reprogramación conserva la original
  y vincula la nueva. Reconstruir solo particiones afectadas (incluida la vieja si la cita cambió de partición).
  Dimensiones pequeñas completas con claves sustitutas estables. Publicación: staging, validación, registro de
  particiones pendientes y completadas; bloquear consultas mientras dura; ante falla no se habilitan hasta completar o
  revertir. Documentar y probar.
- [E2-9] Cuatro consultas en Spark SQL + dashboard Superset obligatorio, filtrables por clínica y periodo de atención,
  con desglose por profesional o servicio, mostrando la última carga.
- [E2-9a] Citas por estado y periodo; reprogramada aparte, no como cancelación.
- [E2-9b] Ausentismo = ausentes / (atendidas + ausentes).
- [E2-9c] Cancelación = canceladas / (reservadas + atendidas + ausentes + canceladas), sin las de estado final
  reprogramada.
- [E2-9d] Anticipación promedio en horas de creación a atención programada, sin reprogramadas; una cita nacida de
  reprogramación usa su propia creación.
- [E2-9] Denominador nulo = sin datos, no cero. Documentar invalidación de caché. Nada parcial durante publicación ni
  desde la caché.
- [E2-10] Solo datos sintéticos; sin notas, identificaciones ni contactos de pacientes en crudos, warehouse ni logs.
  RLS en todos los datasets; filtro de dashboard no es autorización. Cuentas de clínica sin edición, sin SQL Lab, sin
  tablas base. Probar gráficos, datasets, caché, parámetros manipulados y otro dashboard. Credenciales fuera del repo.
- [E2-11] `.env` desde `.env.example` + un único `docker compose up --build -d` levanta y configura todo, sin clics.
  Documentar comandos (datos, carga inicial, DAG, pruebas, limpieza), versiones, puertos y recursos medidos. Persistir
  OLTP, lotes, Parquet, metadatos de Hive y de Superset. Tras reiniciar, las tablas siguen consultables.
- [E2-12] Optimización: una transformación o consulta, cuello de botella identificado con plan o métricas, mismas
  condiciones, ≥ 3 ejecuciones por variante, resultados equivalentes, discutir caché, calentamiento y dispersión.

## Datos y criterios de aceptación [§4]

- [§4] Dos conjuntos: control (verificable a mano: todos los estados, reprogramaciones, duplicados, versión atrasada,
  inválidos) y rendimiento (volumen y semilla ajustables, tamaño justificado). Ambos con ≥ 3 clínicas.
- [§4] Cada prueba dice qué E2 cubre, preparación, resultado esperado y obtenido. CA automatizadas (salvo la
  inspección visual del tablero).
- [CA1] Instalación limpia; tras reiniciar Spark y Hive Metastore las tablas se consultan sin reconstruir nada;
  Superset conserva configuración y dashboard.
- [CA2] Crear y cancelar o finalizar una cita por la API actualiza el warehouse; prueba aparte para la reprogramación.
- [CA3] Duplicados y el mismo lote dos veces dejan iguales hechos e indicadores.
- [CA4] Extracción interrumpida no pierde ni da por listo un archivo incompleto; tarea interrumpida no duplica;
  publicación interrumpida deja las consultas bloqueadas hasta recuperar; ninguna cita ajena desaparece; empates y
  concurrencia del corte.
- [CA5] Inválidos en cuarentena con motivo; versión anterior no revierte.
- [CA6] Indicadores = valores esperados del control, incluidos periodos vacíos y denominadores nulos; las cuatro
  visualizaciones y la actualización tras un lote sin resultados obsoletos.
- [CA7] Con identidad de una clínica no se ve otra, ni manipulando parámetros, datasets o caché; con cuentas
  restringidas.
- [CA8] Regresión de la Etapa 1 (reserva concurrente, autenticación, aislamiento) y el experimento se reproduce.
- [§5] Grupo de dos: SCD tipo 1, explicando la historia que se pierde.

## Entrega [§6, §7]

- [§6] Entrega a más tardar a las 10:00 p. m.; −5 puntos por cada periodo de hasta 24 h de atraso.
- [§7] Código + enlace a GitHub con commit o tag de esta entrega y de la Etapa 1, historial de aportes. Sin
  `node_modules`, `.venv`, dependencias instaladas, credenciales ni volúmenes generados.
- [§7] Documentación en Markdown dentro del repo (Word o PDF no la sustituyen): README reproducible, diagrama de
  arquitectura, esquemas de extracción, modelo dimensional y diccionario, DAG, fórmulas, decisiones,
  particionamiento, ubicaciones Parquet, validaciones, protocolo de publicación y recuperación, corte, idempotencia,
  orden, fallas, aislamiento, matriz requisito–prueba–evidencia, informe de rendimiento.
- [§7] Resultados verificables: conjunto de control con esperados, parámetros y semilla, reportes de pruebas, logs.
  Capturas no sustituyen código.
- [§7] Video ≤ 10 min: operación OLTP → indicador en Superset, dashboard y filtros, DAG, repetición sin duplicados,
  recuperación de una carga interrumpida.
- [§7] Declaración de IA: herramientas, partes donde se usaron y verificaciones del grupo.

## Evaluación [§8, §9]

- [§8] Cada integrante sigue un registro de la transacción al indicador, explica dónde se evita un duplicado y
  justifica la separación de herramientas. Pueden pedir repetir un lote, inyectar una versión vieja, consultar otra
  clínica o explicar el avance del punto de control.
- [§8] Se puede usar IA sin sustituir el aprendizaje; declararla no se penaliza; ocultarla agrava una falta.
- [R*] Pesos para grupo de dos: R1 12, R2 17, R3 11, R4 17, R5 8, R6 5, R8 15, R9 15 (R7 no aplica). Niveles: 100,
  75, 50, 25, 0 %.
- [R9] Profesionalidad: compose reproducible, código con responsabilidades claras, docs Markdown completas, commits
  atribuibles, video y declaración de IA. El número de commits por sí solo no mide el aporte.
- [§9] Más servicios o una interfaz más elaborada no compensan requisitos incumplidos. Una falla se descuenta una sola
  vez, en el criterio de su causa.
