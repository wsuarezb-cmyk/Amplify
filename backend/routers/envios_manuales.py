import logging

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile

from backend.config import get_settings
from backend.connectors.gcs_connector import GCSConnector
from backend.dependencies import get_bq, get_current_user
from backend.models.auth import UserContext
from backend.models.envios_manuales import (
    EnvioSolicitudResponse,
    EnviosCatalogosResponse,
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
