"""Formato único de los errores de los proveedores de modelos: código HTTP y estado conocido,
o el tipo del error si no hubo respuesta.

Quien relanza usa `from None`, para que las trazas lleven solo este formato."""
import re


class ErrorProveedor(Exception):
    """El de los proveedores que no pasan al respaldo (ver ProveedorNoDisponible). La excepción es
    AnthropicNoDisponible, su subclase, que sí pasa."""


def causa(exc: Exception) -> str:
    """Qué falló, para el registro. Sirve con las excepciones de openai, anthropic y requests."""
    codigo = getattr(exc, "status_code", None)
    if codigo is None:
        codigo = getattr(getattr(exc, "response", None), "status_code", None)
    if not isinstance(codigo, int):
        return type(exc).__name__
    cuerpo = getattr(exc, "body", None)
    if isinstance(cuerpo, list) and cuerpo:
        cuerpo = cuerpo[0]
    error = cuerpo.get("error", cuerpo) if isinstance(cuerpo, dict) else None
    estado = error.get("status") if isinstance(error, dict) else None
    conocido = isinstance(estado, str) and re.fullmatch(r"[A-Z_]{3,40}", estado)
    return f"HTTP {codigo}" + (f" {estado}" if conocido else "")
