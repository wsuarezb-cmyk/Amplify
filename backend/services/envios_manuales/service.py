import json
import logging
import re
import secrets
from datetime import datetime, timezone

from google.cloud.bigquery import ScalarQueryParameter

from backend.config import Settings
from backend.connectors.bigquery_connector import BigQueryConnector
from backend.connectors.gcs_connector import GCSConnector
from backend.models.envios_manuales import (
    EnvioEstadoEvent,
    EnvioSolicitudDetalle,
    EnvioSolicitudListItem,
    EnvioSolicitudResponse,
    EnviosSolicitudesResponse,
)
from backend.services.envios_manuales.archivo import ArchivoXlsxValidado
from backend.services.envios_manuales.campos import validar_nombre_envio
from backend.services.envios_manuales.catalogos import AREAS, obtener_mid

logger = logging.getLogger(__name__)

_BITACORA_COLUMNS = (
    "request_id, nombre_envio, area, pais, mid, estado, detalle, ts"
)
_EMAIL_PATTERN = re.compile(
    r"[\w.!#$%&'*+/=?^`{|}~-]+@([\w-]+(?:\.[\w-]+)+)",
    flags=re.ASCII,
)
_MAX_BITACORA_DETAIL_CHARS = 1000
_SAFE_NAME_PATTERN = re.compile(r"[A-Za-z0-9_-]+")


def _sanitize_bitacora_detail(detail: str | None) -> str | None:
    if not detail:
        return None
    masked = _EMAIL_PATTERN.sub(r"•••@\1", detail)
    return masked[:_MAX_BITACORA_DETAIL_CHARS]


def _manual_decision(estado: str, detalle: str | None) -> str | None:
    if estado == "QA_ALERTA" and (detalle or "").startswith("Aprobado manualmente por "):
        return "APROBAR"
    if estado == "RECHAZADO" and (detalle or "").startswith("Rechazado manualmente por "):
        return "RECHAZAR"
    return None


def _list_item_from_row(row: dict) -> EnvioSolicitudListItem:
    values = dict(row)
    detail = values.pop("estado_detalle", None)
    values["decision_manual"] = _manual_decision(values.get("estado"), detail)
    return EnvioSolicitudListItem(**values)


class EnvioCompensacionError(RuntimeError):
    pass


class EnviosManualesService:
    def __init__(
        self,
        bq: BigQueryConnector,
        storage: GCSConnector,
        settings: Settings,
    ) -> None:
        self.bq = bq
        self.storage = storage
        self.max_nombre_length = settings.ENVIOS_MAX_NOMBRE_LENGTH
        prefix = f"{settings.BQ_PROJECT_ID}.{settings.ENVIOS_DATASET}"
        self.solicitudes_table = f"{prefix}.solicitudes"
        self.bitacora_table = f"{prefix}.bitacora_solicitudes"

    def crear_solicitud(
        self,
        *,
        nombre_envio: str,
        nombre_template: str,
        area: str,
        mid_id: str,
        sheet_name: str,
        archivo: ArchivoXlsxValidado,
        solicitante: str,
    ) -> EnvioSolicitudResponse:
        nombre_envio = validar_nombre_envio(nombre_envio, self.max_nombre_length)
        area = area.strip()
        if area not in AREAS:
            raise ValueError("Selecciona un área válida.")

        mid = obtener_mid(mid_id.strip())
        if mid is None:
            raise ValueError("Selecciona un MID activo.")

        nombre_template = nombre_template.strip()
        if not nombre_template:
            raise ValueError("El nombre de template es obligatorio.")
        sheet_name = sheet_name.strip()
        if not sheet_name:
            raise ValueError("El nombre de hoja es obligatorio.")

        created_at = datetime.now(timezone.utc)
        existing = self._find_idempotent_request(
            solicitante=solicitante,
            nombre_envio=nombre_envio,
            nombre_template=nombre_template,
            area=area,
            pais=mid.pais,
            mid_id=mid.mid_id,
            sheet_name=sheet_name,
            file_hash=archivo.file_hash,
            created_at=created_at,
        )
        if existing:
            return EnvioSolicitudResponse(
                request_id=existing["request_id"],
                estado=existing["estado"],
                created_at=existing["created_at"],
                existente=True,
            )

        request_id = f"REQ_{created_at:%Y%m%d}_{secrets.token_hex(4).upper()}"
        object_path = f"solicitudes/{request_id}/original.xlsx"
        gcs_uri = f"gs://{self.storage.bucket_name}/{object_path}"
        self.storage.upload_bytes(
            object_path,
            archivo.contenido,
            content_type=(
                "application/vnd.openxmlformats-officedocument."
                "spreadsheetml.sheet"
            ),
            metadata={"nombre_archivo_original": archivo.nombre_archivo},
        )

        params = [
            ScalarQueryParameter("request_id", "STRING", request_id),
            ScalarQueryParameter("nombre_envio", "STRING", nombre_envio),
            ScalarQueryParameter("area", "STRING", area),
            ScalarQueryParameter("pais", "STRING", mid.pais),
            ScalarQueryParameter("mid", "STRING", mid.mid_id),
            ScalarQueryParameter("sheet_name", "STRING", sheet_name),
            ScalarQueryParameter("gcs_uri", "STRING", gcs_uri),
            ScalarQueryParameter("file_hash", "STRING", archivo.file_hash),
            ScalarQueryParameter("solicitante", "STRING", solicitante),
            ScalarQueryParameter(
                "extras",
                "STRING",
                json.dumps({"nombre_template": nombre_template}, ensure_ascii=False),
            ),
            ScalarQueryParameter("form_version", "INT64", 2),
            ScalarQueryParameter("created_at", "TIMESTAMP", created_at),
            ScalarQueryParameter("estado", "STRING", "RECIBIDO"),
            ScalarQueryParameter(
                "detalle", "STRING", "Solicitud recibida por Amplify."
            ),
            ScalarQueryParameter("ts", "TIMESTAMP", created_at),
        ]
        sql = f"""BEGIN TRANSACTION;
INSERT INTO `{self.solicitudes_table}` (
  request_id, nombre_envio, area, pais, mid, sheet_name, gcs_uri,
  file_hash, solicitante, extras, form_version, created_at
) VALUES (
  @request_id, @nombre_envio, @area, @pais, @mid, @sheet_name, @gcs_uri,
  @file_hash, @solicitante, PARSE_JSON(@extras), @form_version, @created_at
);
INSERT INTO `{self.bitacora_table}` ({_BITACORA_COLUMNS})
VALUES (
  @request_id, @nombre_envio, @area, @pais, @mid, @estado, @detalle, @ts
);
COMMIT TRANSACTION;"""

        try:
            self.bq.execute_transaction(sql, params=params)
        except Exception as exc:
            try:
                self.storage.delete(object_path)
            except Exception as cleanup_exc:
                logger.error(
                    "No se pudo limpiar el objeto tras fallar el registro "
                    "(request_id=%s, tipo=%s)",
                    request_id,
                    type(cleanup_exc).__name__,
                )
                raise EnvioCompensacionError(
                    "Falló el registro y no se pudo completar la limpieza del archivo."
                ) from cleanup_exc
            raise

        return EnvioSolicitudResponse(
            request_id=request_id,
            estado="RECIBIDO",
            created_at=created_at,
            existente=False,
        )

    def listar_solicitudes(
        self,
        *,
        solicitante: str,
        limit: int,
        offset: int,
    ) -> EnviosSolicitudesResponse:
        rows = self.bq.query(
            f"""WITH ultimo_evento AS (
  SELECT
    request_id,
    estado,
    ts,
    detalle,
    ROW_NUMBER() OVER (PARTITION BY request_id ORDER BY ts DESC) AS numero
  FROM `{self.bitacora_table}`
)
SELECT
  s.request_id,
  s.nombre_envio,
  s.area,
  s.pais,
  s.mid,
  s.created_at,
  e.estado,
  e.ts AS estado_ts,
  e.detalle AS estado_detalle
FROM `{self.solicitudes_table}` AS s
LEFT JOIN ultimo_evento AS e
  ON e.request_id = s.request_id
  AND e.numero = 1
WHERE s.solicitante = @solicitante
ORDER BY s.created_at DESC
LIMIT @limit OFFSET @offset""",
            params=[
                ScalarQueryParameter("solicitante", "STRING", solicitante),
                ScalarQueryParameter("limit", "INT64", limit + 1),
                ScalarQueryParameter("offset", "INT64", offset),
            ],
        )
        has_more = len(rows) > limit
        items = [_list_item_from_row(row) for row in rows[:limit]]
        return EnviosSolicitudesResponse(items=items, has_more=has_more)

    def listar_solicitudes_por_decidir(
        self,
        *,
        limit: int,
        offset: int,
    ) -> EnviosSolicitudesResponse:
        rows = self.bq.query(
            f"""WITH ultimo_evento AS (
  SELECT
    request_id,
    estado,
    ts,
    detalle,
    ROW_NUMBER() OVER (PARTITION BY request_id ORDER BY ts DESC) AS numero
  FROM `{self.bitacora_table}`
)
SELECT
  s.request_id,
  s.nombre_envio,
  s.area,
  s.pais,
  s.mid,
  s.created_at,
  e.estado,
  e.ts AS estado_ts,
  e.detalle AS estado_detalle
FROM `{self.solicitudes_table}` AS s
JOIN ultimo_evento AS e
  ON e.request_id = s.request_id
  AND e.numero = 1
WHERE e.estado IN ('QA_ERROR', 'QA_ALERTA')
  AND NOT (
    e.estado = 'QA_ALERTA'
    AND STARTS_WITH(COALESCE(e.detalle, ''), 'Aprobado manualmente por ')
  )
ORDER BY s.created_at DESC
LIMIT @limit OFFSET @offset""",
            params=[
                ScalarQueryParameter("limit", "INT64", limit + 1),
                ScalarQueryParameter("offset", "INT64", offset),
            ],
        )
        has_more = len(rows) > limit
        items = [_list_item_from_row(row) for row in rows[:limit]]
        return EnviosSolicitudesResponse(items=items, has_more=has_more)

    def obtener_solicitud(
        self,
        *,
        request_id: str,
        solicitante: str,
        ver_todas: bool = False,
        es_admin: bool = False,
    ) -> EnvioSolicitudDetalle | None:
        rows = self.bq.query(
            f"""SELECT
  s.request_id,
  s.nombre_envio,
  s.area,
  s.pais,
  s.mid,
  s.created_at,
  b.estado,
  b.ts AS estado_ts,
  b.detalle AS evento_detalle
FROM `{self.solicitudes_table}` AS s
LEFT JOIN `{self.bitacora_table}` AS b
  ON b.request_id = s.request_id
WHERE s.request_id = @request_id
  AND (@ver_todas OR s.solicitante = @solicitante)
ORDER BY b.ts ASC""",
            params=[
                ScalarQueryParameter("request_id", "STRING", request_id),
                ScalarQueryParameter("solicitante", "STRING", solicitante),
                ScalarQueryParameter("ver_todas", "BOOL", ver_todas),
            ],
        )
        if not rows:
            return None

        eventos = []
        for row in rows:
            if not row.get("estado"):
                continue
            detail = _sanitize_bitacora_detail(row.get("evento_detalle"))
            eventos.append(
                EnvioEstadoEvent(
                    estado=row["estado"],
                    ts=row.get("estado_ts"),
                    detalle=detail,
                    decision_manual=_manual_decision(row["estado"], detail),
                )
            )
        latest_event = eventos[-1] if eventos else None
        estado_decidible = latest_event and latest_event.estado in {"QA_ERROR", "QA_ALERTA"}
        puede_decidir = bool(
            es_admin
            and estado_decidible
            and latest_event.ts is not None
            and latest_event.decision_manual != "APROBAR"
        )
        return EnvioSolicitudDetalle(
            request_id=rows[0]["request_id"],
            nombre_envio=rows[0].get("nombre_envio"),
            area=rows[0].get("area"),
            pais=rows[0].get("pais"),
            mid=rows[0].get("mid"),
            created_at=rows[0]["created_at"],
            estado=latest_event.estado if latest_event else None,
            estado_ts=latest_event.ts if latest_event else None,
            decision_manual=latest_event.decision_manual if latest_event else None,
            eventos=eventos,
            puede_decidir=puede_decidir,
            puede_descargar_de=bool(latest_event and latest_event.estado == "SUBIDO"),
        )

    def descargar_data_extension(
        self,
        *,
        request_id: str,
        nombre_envio: str | None,
    ) -> tuple[str, bytes] | None:
        """El nombre va a la ruta de GCS y a la cabecera: solo caracteres seguros."""
        if not nombre_envio or not _SAFE_NAME_PATTERN.fullmatch(nombre_envio):
            return None
        filename = f"DE_{nombre_envio}.xlsx"
        content = self.storage.download_bytes(
            f"solicitudes/{request_id}/salida/{filename}"
        )
        if content is None:
            return None
        return filename, content

    def registrar_decision(
        self,
        *,
        request_id: str,
        accion: str,
        motivo: str,
        estado_esperado: str,
        ts_esperado: str,
        usuario_email: str,
    ) -> int:
        if accion not in {"APROBAR", "RECHAZAR"}:
            raise ValueError("La acción de decisión no es válida.")
        try:
            expected_timestamp = datetime.fromisoformat(
                ts_esperado.replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise ValueError("El timestamp esperado no es válido.") from exc

        approved = accion == "APROBAR"
        new_state = "QA_ALERTA" if approved else "RECHAZADO"
        action_text = "Aprobado" if approved else "Rechazado"
        username = usuario_email.partition("@")[0]
        detail = f"{action_text} manualmente por {username}: {motivo.strip()}"
        sql = f"""INSERT INTO `{self.bitacora_table}`
  (request_id, nombre_envio, area, pais, mid, estado, detalle, ts)
SELECT
  u.request_id,
  u.nombre_envio,
  u.area,
  u.pais,
  u.mid,
  @estado_nuevo,
  @detalle,
  CURRENT_TIMESTAMP()
FROM (
  SELECT request_id, nombre_envio, area, pais, mid, estado, detalle, ts
  FROM `{self.bitacora_table}`
  WHERE request_id = @request_id
  QUALIFY ROW_NUMBER() OVER (ORDER BY ts DESC) = 1
) AS u
WHERE u.estado = @estado_esperado
  AND u.ts = @ts_esperado
  AND u.estado IN ('QA_ERROR', 'QA_ALERTA')
  AND NOT (
    u.estado = 'QA_ALERTA'
    AND STARTS_WITH(COALESCE(u.detalle, ''), 'Aprobado manualmente por ')
  )"""
        affected_rows = self.bq.execute_dml(
            sql,
            params=[
                ScalarQueryParameter("estado_nuevo", "STRING", new_state),
                ScalarQueryParameter("detalle", "STRING", detail),
                ScalarQueryParameter("request_id", "STRING", request_id),
                ScalarQueryParameter("estado_esperado", "STRING", estado_esperado),
                ScalarQueryParameter("ts_esperado", "TIMESTAMP", expected_timestamp),
            ],
        )
        if affected_rows not in {0, 1}:
            raise RuntimeError(
                "La decisión afectó un número inesperado de eventos en BigQuery."
            )
        return affected_rows

    def _find_idempotent_request(
        self,
        *,
        solicitante: str,
        nombre_envio: str,
        nombre_template: str,
        area: str,
        pais: str,
        mid_id: str,
        sheet_name: str,
        file_hash: str,
        created_at: datetime,
    ) -> dict | None:
        rows = self.bq.query(
            f"""WITH candidata AS (
  SELECT
    s.request_id,
    s.created_at
  FROM `{self.solicitudes_table}` AS s
  WHERE s.solicitante = @solicitante
    AND s.nombre_envio = @nombre_envio
    AND s.area = @area
    AND s.pais = @pais
    AND s.mid = @mid
    AND s.sheet_name = @sheet_name
    AND s.file_hash = @file_hash
    AND JSON_VALUE(s.extras, '$.nombre_template') = @nombre_template
    AND s.created_at >= TIMESTAMP_SUB(@created_at, INTERVAL 4 HOUR)
    AND s.created_at <= @created_at
  ORDER BY s.created_at DESC
  LIMIT 1
)
SELECT
  c.request_id,
  c.created_at,
  b.estado
FROM candidata AS c
LEFT JOIN `{self.bitacora_table}` AS b
  ON b.request_id = c.request_id
ORDER BY b.ts DESC
LIMIT 1""",
            params=[
                ScalarQueryParameter("solicitante", "STRING", solicitante),
                ScalarQueryParameter("nombre_envio", "STRING", nombre_envio),
                ScalarQueryParameter("area", "STRING", area),
                ScalarQueryParameter("pais", "STRING", pais),
                ScalarQueryParameter("mid", "STRING", mid_id),
                ScalarQueryParameter("sheet_name", "STRING", sheet_name),
                ScalarQueryParameter("file_hash", "STRING", file_hash),
                ScalarQueryParameter("nombre_template", "STRING", nombre_template),
                ScalarQueryParameter("created_at", "TIMESTAMP", created_at),
            ],
        )
        if not rows:
            return None
        if not rows[0].get("estado"):
            raise RuntimeError(
                "La solicitud existente no tiene un estado en la bitácora."
            )
        return rows[0]
