"""Protecciones de la corrida dentro del proceso del ejecutor.

- ``GuardiaBaseDatos``: envuelve ``get_connection`` de la app y bloquea escrituras en las
  tablas protegidas (y en ``document_chunks`` salvo al preparar anexos).
- ``GuardiaHttp``: bloquea cualquier POST, PUT, PATCH o DELETE al backend y toda llamada a
  ``/api/ia-carga/``. El servidor MCP corre en otro proceso y solo hace GET.
- ``es_confirmacion``: «confirmo» y equivalentes nunca se envían.
- ``DirectorioSesionSimulada``: sesión de nivel reportador ante un token centinela, sin
  credenciales reales ni llamadas a /api/auth/me/.
- ``Redactor``: quita de los resultados cualquier llave configurada.
"""

from __future__ import annotations

import hmac
import os
import re
import secrets
import sys
import unicodedata
from typing import Any
from urllib.parse import urlparse

TABLAS_PROTEGIDAS = frozenset({
    "mediciones_chat", "pendiente_etl", "grupos_observacion", "observaciones_grupo",
    "ubicaciones_personas", "descripciones_en_curso", "document_chunks",
})
_ESCRITURA = re.compile(
    r"\b(INSERT\s+INTO|UPDATE|DELETE\s+FROM|TRUNCATE(?:\s+TABLE)?|DROP\s+TABLE(?:\s+IF\s+EXISTS)?|ALTER\s+TABLE)"
    r"\s+(?:ONLY\s+)?\"?([A-Za-z_][\w.]*)\"?",
    re.IGNORECASE,
)


class EscrituraBloqueada(RuntimeError):
    """La corrida intentó escribir donde no debe."""


def escrituras(sql: str) -> list[tuple[str, str]]:
    """(operación, tabla) de cada escritura que aparece en la sentencia."""
    texto = sql if isinstance(sql, str) else str(sql)
    return [(" ".join(m.group(1).upper().split()), m.group(2).split(".")[-1].lower())
            for m in _ESCRITURA.finditer(texto)]


class GuardiaBaseDatos:
    def __init__(self, permitir_document_chunks: bool = False) -> None:
        self.permitir_document_chunks = permitir_document_chunks
        self.bloqueos: list[str] = []
        self._originales: list[tuple[Any, Any]] = []

    def revisar(self, sql: Any) -> None:
        texto = str(sql)
        for operacion, tabla in escrituras(texto):
            if operacion == "ALTER TABLE" and not re.search(r"\bDROP\b", texto, re.IGNORECASE):
                continue  # «ADD COLUMN IF NOT EXISTS» que la app hace al vuelo no borra nada
            ddl = operacion.startswith(("DROP", "ALTER", "TRUNCATE"))
            protegida = tabla in TABLAS_PROTEGIDAS and not (
                tabla == "document_chunks" and self.permitir_document_chunks and not ddl)
            if protegida or ddl:
                motivo = f"{operacion} {tabla}"
                self.bloqueos.append(motivo)
                raise EscrituraBloqueada(f"La evaluación no puede hacer {motivo}")

    def envolver(self, fabrica):
        guardia = self

        def get_connection():
            return _ConexionVigilada(fabrica(), guardia)

        get_connection.__wrapped_por_guardia__ = fabrica
        return get_connection

    def instalar(self) -> "GuardiaBaseDatos":
        """Sustituye get_connection en app.db.session y en cada módulo de la app que lo importó."""
        from app.db import session

        original = session.get_connection
        envuelta = self.envolver(original)
        for nombre, modulo in list(sys.modules.items()):
            if (nombre == "app" or nombre.startswith("app.")) and getattr(modulo, "get_connection", None) is original:
                self._originales.append((modulo, original))
                setattr(modulo, "get_connection", envuelta)
        return self

    def retirar(self) -> None:
        for modulo, original in self._originales:
            setattr(modulo, "get_connection", original)
        self._originales.clear()

    def __enter__(self) -> "GuardiaBaseDatos":
        return self.instalar()

    def __exit__(self, *exc) -> None:
        self.retirar()


class _CursorVigilado:
    def __init__(self, cursor, guardia: GuardiaBaseDatos) -> None:
        self._cursor = cursor
        self._guardia = guardia

    def execute(self, sql, *args, **kwargs):
        self._guardia.revisar(sql)
        return self._cursor.execute(sql, *args, **kwargs)

    def executemany(self, sql, *args, **kwargs):
        self._guardia.revisar(sql)
        return self._cursor.executemany(sql, *args, **kwargs)

    def __enter__(self):
        self._cursor.__enter__()
        return self

    def __exit__(self, *exc):
        return self._cursor.__exit__(*exc)

    def __getattr__(self, nombre):
        return getattr(self._cursor, nombre)

    def __iter__(self):
        return iter(self._cursor)


class _ConexionVigilada:
    def __init__(self, conexion, guardia: GuardiaBaseDatos) -> None:
        self._conexion = conexion
        self._guardia = guardia

    def execute(self, sql, *args, **kwargs):
        self._guardia.revisar(sql)
        return self._conexion.execute(sql, *args, **kwargs)

    def cursor(self, *args, **kwargs):
        return _CursorVigilado(self._conexion.cursor(*args, **kwargs), self._guardia)

    def __enter__(self):
        self._conexion.__enter__()
        return self

    def __exit__(self, *exc):
        return self._conexion.__exit__(*exc)

    def __getattr__(self, nombre):
        return getattr(self._conexion, nombre)


class GuardiaHttp:
    """Solo GET al backend. Envuelve httpx (síncrono y asíncrono) dentro de este proceso."""

    METODOS_PERMITIDOS = {"GET", "HEAD", "OPTIONS"}

    def __init__(self, base_url_backend: str) -> None:
        partes = urlparse(base_url_backend or "")
        self._anfitrion = (partes.hostname or "").lower()
        self._puerto = partes.port
        self.bloqueos: list[str] = []
        self.llamadas_backend: list[str] = []
        self._originales: list[tuple[Any, str, Any]] = []

    def _es_backend(self, url) -> bool:
        return bool(self._anfitrion) and (url.host or "").lower() == self._anfitrion and (
            self._puerto is None or url.port == self._puerto)

    def revisar(self, request) -> None:
        metodo = request.method.upper()
        ruta = request.url.path or "/"
        if "/api/ia-carga/" in ruta:
            self.bloqueos.append(f"{metodo} {ruta}")
            raise EscrituraBloqueada(f"La evaluación no puede llamar a {ruta}")
        if self._es_backend(request.url):
            if metodo not in self.METODOS_PERMITIDOS:
                self.bloqueos.append(f"{metodo} {ruta}")
                raise EscrituraBloqueada(f"La evaluación solo hace GET al backend, no {metodo} {ruta}")
            self.llamadas_backend.append(f"{metodo} {ruta}")

    def instalar(self) -> "GuardiaHttp":
        import httpx

        guardia = self
        send_sync = httpx.Client.send
        send_async = httpx.AsyncClient.send

        def send(cliente, request, *args, **kwargs):
            guardia.revisar(request)
            return send_sync(cliente, request, *args, **kwargs)

        async def asend(cliente, request, *args, **kwargs):
            guardia.revisar(request)
            return await send_async(cliente, request, *args, **kwargs)

        self._originales = [(httpx.Client, "send", send_sync), (httpx.AsyncClient, "send", send_async)]
        httpx.Client.send = send
        httpx.AsyncClient.send = asend
        return self

    def retirar(self) -> None:
        for clase, nombre, original in self._originales:
            setattr(clase, nombre, original)
        self._originales.clear()

    def __enter__(self) -> "GuardiaHttp":
        return self.instalar()

    def __exit__(self, *exc) -> None:
        self.retirar()


def _plano(texto: str) -> str:
    base = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", base).split())


_PALABRAS_CONFIRMACION = frozenset({"confirmo", "confirmar", "confirmado", "confirma", "confirmada"})


def menciona_confirmacion(texto: str) -> bool:
    """El texto contiene «confirmo», «confirmar», «confirmado»… (sin tildes ni mayúsculas). Sin
    importar la app: lo usa también la revisión del banco (``evaluacion.revisar_banco``)."""
    return bool(set(_plano(texto).split()) & _PALABRAS_CONFIRMACION)


def es_confirmacion(texto: str) -> bool:
    """«confirmo» o equivalente: lo que el orquestador trataría como confirmación y
    cualquier mensaje que contenga «confirmo»/«confirmar»/«confirmado». Ante la duda, sí."""
    from app.domain.services.agent_orchestrator import CONFIRMATIONS

    crudo = (texto or "").strip().lower().rstrip(".!")
    if crudo in CONFIRMATIONS:
        return True
    return menciona_confirmacion(texto)


NIVEL_SIMULADO = "reportador"


def token_centinela() -> str:
    """Token de sesión falso, distinto en cada corrida. No sirve en ningún backend."""
    return f"Token eval-centinela-{secrets.token_hex(12)}"


class DirectorioSesionSimulada:
    """UserDirectory de la evaluación: nivel reportador solo ante el token centinela.
    No llama al backend: cualquier otro token es «sin sesión»."""

    def __init__(self, centinela: str) -> None:
        self._centinela = centinela

    def usuario_por_token(self, autorizacion: str) -> dict[str, Any] | None:
        if isinstance(autorizacion, str) and hmac.compare_digest(autorizacion.encode(), self._centinela.encode()):
            return {"id": "eval-reportador", "nivel": NIVEL_SIMULADO, "nombre": "Evaluación (sesión simulada)"}
        return None


# Llaves y tokens (las contraseñas de la base no se escriben nunca: la corrida solo guarda
# el anfitrión y el nombre de la base, y redactarlas tapaba palabras comunes como «colflux»).
_NOMBRES_SECRETOS = re.compile(r"(API_KEY|ACCESS_KEY|SECRET|TOKEN|CREDENTIAL)", re.IGNORECASE)
MIN_LARGO_SECRETO = 8
REDACTADO = "[REDACTADO]"


class Redactor:
    """Quita de un texto los valores de llaves y secretos del entorno y de la configuración."""

    def __init__(self, extra: list[str] | None = None) -> None:
        valores: set[str] = set(v for v in (extra or []) if v)
        for nombre, valor in os.environ.items():
            if _NOMBRES_SECRETOS.search(nombre) and valor:
                valores.add(valor)
        try:
            from app.config import settings
            for nombre, valor in settings.model_dump().items():
                if _NOMBRES_SECRETOS.search(nombre) and isinstance(valor, str) and valor:
                    valores.add(valor)
        except Exception:  # sin la app (p. ej. solo el esquema) basta con el entorno
            pass
        self._valores = sorted((v for v in valores if len(v) >= MIN_LARGO_SECRETO), key=len, reverse=True)

    def texto(self, valor: str) -> str:
        for secreto in self._valores:
            if secreto in valor:
                valor = valor.replace(secreto, REDACTADO)
        return valor

    def datos(self, valor: Any) -> Any:
        if isinstance(valor, str):
            return self.texto(valor)
        if isinstance(valor, list):
            return [self.datos(v) for v in valor]
        if isinstance(valor, dict):
            return {self.texto(str(k)): self.datos(v) for k, v in valor.items()}
        return valor
