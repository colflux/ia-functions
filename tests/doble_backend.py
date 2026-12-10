"""Doble del backend de COLFLUX para las pruebas de contrato: sin red ni base de datos.

Sustituye ``httpx.Client.send`` (que usan tanto ``httpx.get`` como ``httpx.Client(...)``),
registra cada petición y responde con lo que diga la tabla de rutas. Los errores imitan al
backend real, que responde en dos formas según la vista:

- vistas planas de Django: ``{"error": "..."}``;
- vistas de DRF: ``{"detail": "..."}``;
- y a veces sin JSON: 405 con cuerpo vacío (vistas geo), 404/500 en HTML.
"""

from __future__ import annotations

import re

import httpx

BASE = "https://backend.colflux.test"



def respuesta_error(clave: str, request: httpx.Request) -> httpx.Response:
    estado, json_, crudo, tipo = {
        "401_detail": (401, {"detail": "Las credenciales de autenticación no se proveyeron."}, None, None),
        "403_detail": (403, {"detail": "No tiene permiso para realizar esta acción."}, None, None),
        "404_error": (404, {"error": "El usuario no tiene perfil en la plataforma."}, None, None),
        "404_html": (404, None, b"<!doctype html><h1>Not Found</h1>", "text/html; charset=utf-8"),
        "405_vacio": (405, None, b"", None),
        "405_error": (405, {"error": "Método no permitido."}, None, None),
        "405_detail": (405, {"detail": 'Method "GET" not allowed.'}, None, None),
        "500_html": (500, None, b"<h1>Server Error (500)</h1>", "text/html; charset=utf-8"),
    }[clave]
    if json_ is not None:
        return httpx.Response(estado, json=json_, request=request)
    cabeceras = {"content-type": tipo} if tipo else {}
    return httpx.Response(estado, content=crudo, headers=cabeceras, request=request)


ERRORES_NO_JSON = ["405_vacio", "404_html", "500_html"]
ERRORES_JSON = ["401_detail", "403_detail", "404_error", "405_error", "405_detail"]

SITIOS = {"type": "FeatureCollection", "features": [{
    "type": "Feature", "geometry": {"type": "Point", "coordinates": [-73.5, 4.6]},
    "properties": {"id": 105, "nombre": "Calostros", "vereda": "Vereda Uno", "municipio": "Municipio",
                   "departamento": "Departamento", "unidades_muestreo": [{"nombre": "UM1"}]}}]}
RESUMEN = {"features": [{"properties": {"id": 105, "promedio": 3.1, "vereda": 1, "municipio": 2,
                                         "departamento": 3}}]}
SERIES = {"resultados": [{"fecha": "2025-10-07", "valor": 3.1, "unidad": "umol_m2_s"}]}
PROYECTOS = [{"id": 3, "nombre": "Proyecto Ejemplo"}]
DATOS = {"total": 0, "resultados": []}
CAMPOS = {"modelos": {"SubmuestraGEI": [{"campo": "gas", "obligatorio": True}]}}

_OK = [
    (r"/api/auth/me/", {"id": 1, "nivel": "reportador"}),
    (r"/api/etl/campos-destino/", CAMPOS),
    (r"/api/geo/sitios/", SITIOS),
    (r"/api/geo/resumen/", RESUMEN),
    (r"/api/geo/series/", SERIES),
    (r"/api/proyectos/", PROYECTOS),
    (r"/api/proyectos/\d+/datos/", DATOS),
]


class BackendDoble:
    """``errores``: ruta exacta (o regex) → nombre en ERRORES; el resto responde 200 con datos."""

    def __init__(self, errores: dict[str, str] | None = None, nivel: str = "reportador") -> None:
        self.errores = errores or {}
        self.nivel = nivel
        self.peticiones: list[tuple[str, str, dict]] = []  # método, ruta, cabeceras

    @property
    def rutas(self) -> set[tuple[str, str]]:
        """(método, ruta) con los ids numéricos como <id>."""
        return {(m, re.sub(r"/proyectos/\d+/", "/proyectos/<id>/", r)) for m, r, _ in self.peticiones}

    def __call__(self, cliente, request: httpx.Request, *args, **kwargs) -> httpx.Response:
        ruta = request.url.path
        assert str(request.url).startswith(BASE), f"petición fuera del backend de prueba: {request.url}"
        self.peticiones.append((request.method, ruta, dict(request.headers)))
        for patron, clave in self.errores.items():
            if re.fullmatch(patron, ruta):
                return respuesta_error(clave, request)
        if request.method != "GET":
            return httpx.Response(405, content=b"", request=request)
        for patron, cuerpo in _OK:
            if re.fullmatch(patron, ruta):
                if ruta == "/api/auth/me/":
                    cuerpo = {**cuerpo, "nivel": self.nivel}
                return httpx.Response(200, json=cuerpo, request=request)
        return respuesta_error("404_html", request)


def instalar(monkeypatch, errores: dict[str, str] | None = None, nivel: str = "reportador") -> BackendDoble:
    doble = BackendDoble(errores, nivel)
    original = httpx.Client.send

    def enviar(cliente, request, *a, **k):
        # El TestClient de FastAPI también es un httpx.Client: solo se intercepta lo que va al backend.
        if str(request.url).startswith(BASE):
            return doble(cliente, request, *a, **k)
        return original(cliente, request, *a, **k)

    monkeypatch.setattr(httpx.Client, "send", enviar)
    return doble
