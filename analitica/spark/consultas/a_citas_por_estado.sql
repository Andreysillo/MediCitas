-- Indicador a) Cantidad de citas por estado y mes de atencion.
-- REPROGRAMADA es un estado propio, separado de CANCELADA. Un mes sin citas no tiene filas.
-- Variables: clinica, desde, hasta y desglose (docs/etapa2/11-indicadores.md).
SELECT
    c.identificador     AS clinica,
    f.anio_mes_atencion AS mes,
    CASE '${desglose}' WHEN 'profesional' THEN p.nombre WHEN 'servicio' THEN s.nombre ELSE 'Total' END AS desglose,
    f.estado            AS estado,
    COUNT(*)            AS citas
FROM medicitas_dw.fact_cita f
JOIN medicitas_dw.dim_clinica     c ON c.clinica_key = f.clinica_key
JOIN medicitas_dw.dim_profesional p ON p.profesional_key = f.profesional_key
JOIN medicitas_dw.dim_servicio    s ON s.servicio_key = f.servicio_key
CROSS JOIN (SELECT 1 AS capa FROM medicitas_dw.etl_ultima_carga
            HAVING COUNT(*) = 1 AND MAX(estado_capa) = 'DISPONIBLE') disponible
WHERE f.anio_mes_atencion BETWEEN '${desde}' AND '${hasta}'
  AND '${clinica}' IN ('todas', c.identificador)
GROUP BY c.identificador, f.anio_mes_atencion, f.estado,
    CASE '${desglose}' WHEN 'profesional' THEN p.nombre WHEN 'servicio' THEN s.nombre ELSE 'Total' END,
    CASE '${desglose}' WHEN 'profesional' THEN p.profesional_key WHEN 'servicio' THEN s.servicio_key END
ORDER BY clinica, mes, desglose, estado;
