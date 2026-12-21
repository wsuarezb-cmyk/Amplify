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
