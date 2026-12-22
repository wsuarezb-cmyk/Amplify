import logging

from google.api_core.exceptions import GoogleAPICallError
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile

from backend.config import get_settings
from backend.connectors.gcs_connector import GCSConnector
from backend.dependencies import get_bq, get_current_user
from backend.models.auth import UserContext
from backend.models.envios_manuales import (
    EnvioSolicitudResponse,
    EnvioSolicitudDetalle,
    EnviosCatalogosResponse,
    EnviosSolicitudesResponse,
)
from backend.services.envios_manuales.archivo import validar_archivo_xlsx
from backend.services.envios_manuales.catalogos import obtener_catalogos
from backend.services.envios_manuales.service import (
    EnvioCompensacionError,
    EnviosManualesService,
)

logger = logging.getLogger(__name__)
router = APIRouter()


def _get_service() -> EnviosManualesService:
    settings = get_settings()
    return EnviosManualesService(
        get_bq(),
        GCSConnector.desde_settings(settings),
        settings,
    )


@router.get("/catalogos", response_model=EnviosCatalogosResponse)
def get_catalogos(user: UserContext = Depends(get_current_user)):
    return obtener_catalogos()


@router.get("/solicitudes", response_model=EnviosSolicitudesResponse)
def list_solicitudes(
    limit: int = Query(default=25, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    user: UserContext = Depends(get_current_user),
):
    try:
        return _get_service().listar_solicitudes(
            solicitante=user.email,
            limit=limit,
            offset=offset,
        )
    except GoogleAPICallError as exc:
        logger.error(
            "Error listando solicitudes de Envíos manuales (tipo=%s)",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=500,
            detail="No se pudieron cargar las solicitudes.",
        ) from exc


@router.get(
    "/solicitudes/{request_id}",
    response_model=EnvioSolicitudDetalle,
)
def get_solicitud(
    request_id: str,
    user: UserContext = Depends(get_current_user),
):
    try:
        solicitud = _get_service().obtener_solicitud(
            request_id=request_id,
            solicitante=user.email,
        )
    except GoogleAPICallError as exc:
        logger.error(
            "Error consultando solicitud de Envíos manuales (tipo=%s)",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=500,
            detail="No se pudo cargar el detalle de la solicitud.",
        ) from exc
    if solicitud is None:
        raise HTTPException(status_code=404, detail="Solicitud no encontrada.")
    return solicitud


@router.post(
    "/solicitudes",
    response_model=EnvioSolicitudResponse,
    status_code=201,
)
def create_solicitud(
    response: Response,
    nombre_envio: str = Form(...),
    nombre_template: str = Form(...),
    area: str = Form(...),
    mid_id: str = Form(...),
    sheet_name: str = Form(...),
    archivos: list[UploadFile] = File(..., alias="archivo"),
    user: UserContext = Depends(get_current_user),
):
    if len(archivos) != 1:
        for upload in archivos:
            upload.file.close()
        raise HTTPException(
            status_code=422,
            detail="Adjunta exactamente un archivo .xlsx.",
        )

    upload = archivos[0]
    try:
        settings = get_settings()
        if not settings.ENVIOS_GCS_BUCKET.strip():
            raise HTTPException(
                status_code=503,
                detail="El almacenamiento de Envíos manuales no está configurado.",
            )
        content = upload.file.read(settings.ENVIOS_MAX_FILE_BYTES + 1)
        archivo = validar_archivo_xlsx(
            upload.filename or "",
            content,
            settings.ENVIOS_MAX_FILE_BYTES,
        )
        result = _get_service().crear_solicitud(
            nombre_envio=nombre_envio,
            nombre_template=nombre_template,
            area=area,
            mid_id=mid_id,
            sheet_name=sheet_name,
            archivo=archivo,
            solicitante=user.email,
        )
        if result.existente:
            response.status_code = 200
        return result
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except EnvioCompensacionError as exc:
        logger.error(
            "Error compensando solicitud de Envíos manuales (tipo=%s)",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=500,
            detail="No se pudo completar la solicitud. Contacta al equipo de soporte.",
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "Error creando solicitud de Envíos manuales (tipo=%s)",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=500,
            detail="No se pudo registrar la solicitud.",
        ) from exc
    finally:
        upload.file.close()
