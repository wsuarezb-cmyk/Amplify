from backend.models.envios_manuales import EnviosCatalogosResponse, MidOption


AREAS = ("CRM", "Comercial", "Sellers")
_MIDS = (
    MidOption(nombre_mid="CL_Sellers", mid_id="520000687", pais="CL"),
    MidOption(
        nombre_mid="CL_Operacionales_Sellers",
        mid_id="520002550",
        pais="CL",
    ),
    MidOption(nombre_mid="CL_Sellers_TRX", mid_id="520005382", pais="CL"),
    MidOption(nombre_mid="CO_Sellers", mid_id="520000690", pais="CO"),
    MidOption(
        nombre_mid="CO_Operacionales_Sellers",
        mid_id="520002569",
        pais="CO",
    ),
    MidOption(nombre_mid="PE_Sellers", mid_id="520000688", pais="PE"),
    MidOption(
        nombre_mid="PE_Operacionales_Sellers",
        mid_id="520002551",
        pais="PE",
    ),
)
_MIDS_BY_ID = {mid.mid_id: mid for mid in _MIDS}


def obtener_catalogos() -> EnviosCatalogosResponse:
    return EnviosCatalogosResponse(
        areas=list(AREAS),
        mids=list(_MIDS),
        paises=sorted({mid.pais for mid in _MIDS}),
    )


def obtener_mid(mid_id: str) -> MidOption | None:
    return _MIDS_BY_ID.get(mid_id)
