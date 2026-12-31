from datetime import datetime

from pydantic import BaseModel


class MidOption(BaseModel):
    nombre_mid: str
    mid_id: str
    pais: str


class EnviosCatalogosResponse(BaseModel):
    areas: list[str]
    mids: list[MidOption]
    paises: list[str]


class EnvioSolicitudResponse(BaseModel):
    request_id: str
    estado: str
    created_at: datetime
    existente: bool = False


class EnvioEstadoEvent(BaseModel):
    estado: str
    ts: datetime | None = None
    detalle: str | None = None


class EnvioSolicitudListItem(BaseModel):
    request_id: str
    nombre_envio: str | None = None
    area: str | None = None
    pais: str | None = None
    mid: str | None = None
    created_at: datetime
    estado: str | None = None
    estado_ts: datetime | None = None


class EnviosSolicitudesResponse(BaseModel):
    items: list[EnvioSolicitudListItem]
    has_more: bool


class EnvioSolicitudDetalle(EnvioSolicitudListItem):
    eventos: list[EnvioEstadoEvent]
