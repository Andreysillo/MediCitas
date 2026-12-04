-- Indicador d) Anticipacion promedio = horas entre la creacion de la cita y su atencion programada.
-- Las REPROGRAMADAS no cuentan. La cita nueva que nace de una reprogramacion usa su propia fecha de creacion.
-- Si no queda ninguna cita el resultado es NULL (sin datos), no 0.
-- Variables: clinica, desde, hasta y desglose (docs/etapa2/11-indicadores.md).
SELECT
    c.identificador AS clinica,
    m.anio_mes      AS mes,
    CASE '${desglose}' WHEN 'profesional' THEN p.nombre WHEN 'servicio' THEN s.nombre ELSE 'Total' END AS desglose,
    COUNT(CASE WHEN f.es_reprogramada = 0 THEN 1 END) AS no_reprogramadas,
    ROUND(AVG(CASE WHEN f.es_reprogramada = 0 THEN f.anticipacion_horas END), 2) AS anticipacion_horas
FROM medicitas_dw.dim_clinica c
-- Cada clinica con cada mes pedido: un mes sin citas tambien aparece, sin datos.
CROSS JOIN (SELECT DISTINCT anio_mes FROM medicitas_dw.dim_fecha
            WHERE anio_mes BETWEEN '${desde}' AND '${hasta}') m
CROSS JOIN (SELECT 1 AS capa FROM medicitas_dw.etl_ultima_carga
            HAVING COUNT(*) = 1 AND MAX(estado_capa) = 'DISPONIBLE') disponible
LEFT JOIN medicitas_dw.fact_cita f ON f.clinica_key = c.clinica_key AND f.anio_mes_atencion = m.anio_mes
                                  AND f.anio_mes_atencion BETWEEN '${desde}' AND '${hasta}'
LEFT JOIN medicitas_dw.dim_profesional p ON p.profesional_key = f.profesional_key
LEFT JOIN medicitas_dw.dim_servicio    s ON s.servicio_key = f.servicio_key
WHERE c.clinica_key <> -1
  AND '${clinica}' IN ('todas', c.identificador)
GROUP BY c.identificador, m.anio_mes,
    CASE '${desglose}' WHEN 'profesional' THEN p.nombre WHEN 'servicio' THEN s.nombre ELSE 'Total' END,
    CASE '${desglose}' WHEN 'profesional' THEN p.profesional_key WHEN 'servicio' THEN s.servicio_key END
ORDER BY clinica, mes, desglose;
