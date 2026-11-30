"""ETL de MediCitas con PySpark (Etapa 2, Persona B).

Módulos:
- `esquemas`: esquemas explícitos del lote crudo (contrato 1) y de la cita normalizada, motivos de cuarentena.
- `sesion`: la sesión de Spark en modo local y en UTC.
- `lotes`: la regla del consumidor (solo se lee un lote listo y verificado) y la lectura de sus archivos.
- `calidad`: validación de campos, cuarentena con motivo y normalización de fechas y zonas horarias (E2-5).

Diseño: docs/etapa2/07-transformacion.md.
"""
