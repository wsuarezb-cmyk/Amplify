-- nombre_template se guarda en extras (form_version = 2).
-- El nombre original del archivo se conserva como metadata del objeto en GCS.
CREATE TABLE IF NOT EXISTS
  `bi-fcom-drmb-sell-in-sbx.automatizacion_envios.solicitudes` (
    request_id STRING NOT NULL,
    nombre_envio STRING,
    area STRING,
    pais STRING,
    mid STRING,
    sheet_name STRING,
    gcs_uri STRING,
    file_hash STRING,
    solicitante STRING,
    extras JSON,
    form_version INT64,
    created_at TIMESTAMP
  )
PARTITION BY DATE(created_at);
