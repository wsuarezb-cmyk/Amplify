import re


_NOMBRE_ENVIO_PATTERN = re.compile(r"[A-Za-z0-9_-]+")


def validar_nombre_envio(value: str, max_length: int) -> str:
    if not value:
        raise ValueError("El nombre del envío es obligatorio.")
    if len(value) > max_length:
        raise ValueError(
            f"El nombre del envío no puede superar {max_length} caracteres."
        )
    if _NOMBRE_ENVIO_PATTERN.fullmatch(value) is None:
        raise ValueError(
            "El nombre del envío solo puede contener letras, números, guion y guion bajo."
        )
    return value
