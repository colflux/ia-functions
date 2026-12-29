"""Captura local de los GET de la API pública, para que el ejecutor la lea con ``--copia-api``.

Solo hace GET, sin llaves ni cabecera de autorización, por esta lista blanca (nada más):

    /api/geo/sitios/   /api/geo/resumen/   /api/geo/series/   /api/proyectos/
    /api/proyectos/<id>/datos/   /api/auth/me/   /api/etl/campos-destino/

La consulta solo admite las claves de ``CLAVES_CONSULTA`` (nivel, gas, sitio, categoria, desde,
hasta, vereda, municipio, departamento, vista, limite, offset), una vez cada una y con valores
simples (letras, dígitos y «_ . , : -»).

``/api/auth/me/`` sin llaves responde 401: es lo esperado y queda guardado con su código.
Cada ruta guarda ``{"estado": <código>, "cuerpo": <JSON o texto>}``; una respuesta que no es
200 no aborta la captura. El archivo sigue el formato de ``evaluacion/copia_api.py``
(``fecha``, ``base_url``, ``sha256`` y ``respuestas`` por ruta).

    .venv/bin/python -m evaluacion.capturar_api --salida evaluacion/datos/copia_api.json \\
        [--banco evaluacion/banco/] [--datos] [--pausa 1] [--base-url https://<api pública>]

La dirección sale de ``EVAL_API_PUBLICA_URL`` (bloque «Evaluación» del ``.env`` de la raíz) si no
se pasa ``--base-url``; nunca de ``BACKEND_API_BASE_URL``, que es del stack local. Se rechaza una
dirección local (localhost, 127.0.0.1, host.docker.internal...): la copia es de la API pública.
Si no responde ninguna ruta de datos, o fallan más de la mitad (sin respuesta o HTTP 5xx), la
copia no se escribe y termina con código 2.

La copia debe quedar en ``evaluacion/datos/`` o ``evaluacion/resultados/`` (ignoradas por git) o
fuera del repositorio.
La API pública usa la base compartida: captura en un horario de poco uso.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

from evaluacion.copia_api import FORMATO, sha256_respuestas
from evaluacion.esquema import mensaje_error_so

AYUDA = """Guarda una copia local de los GET de la API pública (la que usa el ejecutor con --copia-api).

Solo hace GET, sin llaves ni cabecera de autorización, por esta lista blanca (nada más):
    /api/geo/sitios/   /api/geo/resumen/   /api/geo/series/   /api/proyectos/
    /api/proyectos/<id>/datos/   /api/auth/me/   /api/etl/campos-destino/
/api/auth/me/ sin llaves responde 401: es lo esperado y queda guardado con su código.
Consulta: solo nivel, gas, sitio, categoria, desde, hasta, vereda, municipio, departamento, vista,
limite y offset, una vez cada una y con valores simples (letras, dígitos y «_ . , : -»).

    .venv/bin/python -m evaluacion.capturar_api --salida evaluacion/datos/copia_api.json \\
        --banco evaluacion/banco/ [--datos] [--pausa 1]

La dirección es EVAL_API_PUBLICA_URL del .env de la raíz (o --base-url): la API pública, http o
https, sin «/api» ni barra final; nunca localhost ni host.docker.internal. Si no responde
ninguna ruta de datos o fallan más de la mitad, no escribe la copia (código 2).
La copia debe quedar en evaluacion/datos/ (ignorada por git; el repositorio es público).
La API pública usa la base compartida: captura en un horario de poco uso. Usa la misma copia en
las 3 repeticiones.
"""

RAIZ = Path(__file__).resolve().parent.parent
RESULTADOS = Path(__file__).resolve().parent / "resultados"
DATOS = Path(__file__).resolve().parent / "datos"
# Carpetas del repositorio que git ignora (.gitignore): lo único del repositorio donde se escribe.
CARPETAS_IGNORADAS = (RESULTADOS, DATOS)

# Lista blanca de rutas (solo la parte de la ruta; la consulta la validan CLAVES_CONSULTA y
# VALOR_CONSULTA en ``ruta_permitida``).
LISTA_BLANCA = (
    re.compile(r"/api/geo/(sitios|resumen|series)/"),
    re.compile(r"/api/proyectos/"),
    re.compile(r"/api/proyectos/\d+/datos/"),
    re.compile(r"/api/auth/me/"),
    re.compile(r"/api/etl/campos-destino/"),
)
# Rutas que siempre se capturan (las preguntas del banco añaden las suyas con --banco).
RUTAS_BASE = (
    "/api/geo/sitios/",
    "/api/geo/resumen/?nivel=sitio",
    "/api/geo/series/",
    "/api/proyectos/",
    "/api/auth/me/",
    "/api/etl/campos-destino/",
)
# Claves de consulta permitidas: los filtros que pasan las herramientas del bot a la API
# (``mcp_server/backend_client.py``: get_resumen, get_series, get_mediciones y get_datos sin
# «filtros», que lleva JSON) y que citan las referencias del banco.
CLAVES_CONSULTA = frozenset({"nivel", "gas", "sitio", "categoria", "desde", "hasta", "vereda", "municipio",
                             "departamento", "vista", "limite", "offset"})
# Valor de una clave: letras, dígitos y «_ . , : -» (ids, gases, categorías, fechas ISO). Sin «%»
# ni «+»: no se aceptan valores codificados.
VALOR_CONSULTA = re.compile(r"[A-Za-z0-9_.,:-]+")
VISTAS_DATOS = ("submuestra_gei", "unidad_muestreo", "clima", "mom", "cos", "biomasa")
LIMITE_DATOS = 5
TIMEOUT_S = 30.0
DIAGNOSTICO_MAX = 500
VARIABLE_URL = "EVAL_API_PUBLICA_URL"
# Hosts del propio equipo o del stack local: nunca son la API pública.
HOSTS_LOCALES = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1", "host.docker.internal",
                           "gateway.docker.internal"})
# Rutas que sin llaves no dan datos (401 esperado): no cuentan para saber si la API respondió.
RUTAS_SIN_DATOS = frozenset({"/api/auth/me/"})
# Más de esta fracción de rutas de datos sin respuesta o con HTTP 5xx: la copia no sirve.
MAX_FALLIDAS = 0.5


class ErrorCaptura(RuntimeError):
    """La captura no se puede hacer (ruta fuera de la lista blanca, salida no permitida…)."""


def ruta_permitida(ruta: str) -> bool:
    """La ruta es relativa, está en la lista blanca y no escapa de ella, y su consulta (si
    tiene) es «clave=valor&...» con claves de CLAVES_CONSULTA, sin repetir, y valores de
    VALOR_CONSULTA."""
    if not isinstance(ruta, str) or not ruta.startswith("/") or ruta.startswith("//") or "\\" in ruta:
        return False
    if any(ord(c) < 33 or ord(c) > 126 for c in ruta) or ".." in ruta or "#" in ruta:
        return False
    partes = urlsplit(ruta)
    if partes.scheme or partes.netloc or not any(p.fullmatch(partes.path) for p in LISTA_BLANCA):
        return False
    return consulta_permitida(partes.query) and not (ruta.endswith("?") and not partes.query)


def consulta_permitida(consulta: str) -> bool:
    """Consulta vacía o «clave=valor&...» con claves permitidas, cada una una vez, y valores sin
    caracteres fuera de VALOR_CONSULTA (se lee el texto crudo, sin decodificar «%XX»)."""
    if not consulta:
        return True
    claves = []
    for par in consulta.split("&"):
        clave, igual, valor = par.partition("=")
        if not igual or clave not in CLAVES_CONSULTA or not VALOR_CONSULTA.fullmatch(valor):
            return False
        claves.append(clave)
    return len(claves) == len(set(claves))


def normalizar_base(url: str, origen: str = "--base-url") -> str:
    """``http(s)://<host>`` sin ruta ni barra final. ``origen`` nombra de dónde salió la dirección
    en los mensajes (``--base-url`` o la variable del .env)."""
    base = (url or "").strip().rstrip("/")
    partes = urlsplit(base)
    if partes.scheme not in ("http", "https") or not partes.netloc or partes.path or partes.query:
        raise ErrorCaptura(f"{origen} debe ser http(s)://<host> sin «/api», sin ruta y sin barra final")
    if partes.username or partes.password:
        raise ErrorCaptura(f"{origen} no admite credenciales")
    return base


def exigir_publica(base: str, origen: str) -> None:
    """Rechaza una dirección del propio equipo o del stack local: la copia es de la API pública."""
    host = (urlsplit(base).hostname or "").lower()
    if host in HOSTS_LOCALES or host.endswith(".localhost"):
        raise ErrorCaptura(f"{origen} apunta a «{host}», que es local (el stack de desarrollo), no la API "
                           f"pública con datos reales. Pon la API pública en {VARIABLE_URL} del .env de la raíz "
                           "(no cambies BACKEND_API_BASE_URL, que es del stack local)")


def rutas_fallidas(respuestas: dict[str, Any]) -> tuple[list[str], int]:
    """(rutas de datos sin respuesta o con HTTP 5xx, total de rutas de datos). /api/auth/me/ no
    cuenta: sin llaves su 401 es lo esperado."""
    datos = {r: x for r, x in respuestas.items() if urlsplit(r).path not in RUTAS_SIN_DATOS}
    fallidas = [r for r, x in datos.items() if x.get("estado") is None or x["estado"] >= 500]
    return fallidas, len(datos)


def exigir_respuestas(respuestas: dict[str, Any], base: str, origen: str) -> None:
    """La copia no se escribe si no respondió ninguna ruta de datos o fallaron más de la mitad."""
    fallidas, total = rutas_fallidas(respuestas)
    if total and (len(fallidas) == total or len(fallidas) > MAX_FALLIDAS * total):
        raise ErrorCaptura(f"{len(fallidas)} de {total} rutas de datos sin respuesta o con error del servidor "
                           f"desde {base} ({origen}): la copia no se escribió. Revisa {VARIABLE_URL} en el .env "
                           "de la raíz (la API pública, sin «/api» ni barra final) y que la API esté arriba, y "
                           "repite el comando")


def validar_salida(salida: Path, que: str = "la copia") -> Path:
    """Fuera del repositorio o dentro de evaluacion/resultados/ o evaluacion/datos/ (ignoradas por
    git). ``que`` nombra lo que se guarda en el mensaje de error («la copia», «la corrida»...)."""
    destino = Path(salida).expanduser().resolve()
    if not destino.is_relative_to(RAIZ):  # fuera del repositorio
        return destino
    if any(destino.is_relative_to(c.resolve()) for c in CARPETAS_IGNORADAS):
        return destino
    raise ErrorCaptura(f"{que} no puede quedar dentro del repositorio ({destino}), que es público: usa "
                       "evaluacion/datos/ o evaluacion/resultados/ (git las ignora) o una ruta fuera de él")


def _cuerpo(respuesta: httpx.Response) -> Any:
    try:
        return respuesta.json()
    except ValueError:
        return respuesta.text[:DIAGNOSTICO_MAX]


def pedir(cliente: httpx.Client, ruta: str) -> dict[str, Any]:
    """Un GET. Un error de red se guarda como estado null con su causa; no aborta."""
    if not ruta_permitida(ruta):
        raise ErrorCaptura(f"ruta fuera de la lista blanca: {ruta}")
    try:
        r = cliente.get(ruta)
    except httpx.HTTPError as exc:
        return {"estado": None, "cuerpo": None, "error": f"{type(exc).__name__}: {str(exc)[:DIAGNOSTICO_MAX]}"}
    return {"estado": r.status_code, "cuerpo": _cuerpo(r)}


def _ids_proyectos(respuesta: dict[str, Any]) -> list[int]:
    cuerpo = respuesta.get("cuerpo")
    filas = cuerpo if isinstance(cuerpo, list) else (cuerpo or {}).get("results") if isinstance(cuerpo, dict) else None
    return sorted({p["id"] for p in filas or [] if isinstance(p, dict) and isinstance(p.get("id"), int)
                   and not isinstance(p.get("id"), bool)})


def capturar(base_url: str, rutas: list[str], *, datos: bool = False, pausa_s: float = 1.0,
             transporte: httpx.BaseTransport | None = None,
             dormir: Callable[[float], None] = time.sleep, ahora: Callable[[], datetime] | None = None,
             al_pedir: Callable[[str, dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Pide cada ruta una vez (en orden, sin paralelismo) y devuelve el documento de la copia."""
    base = normalizar_base(base_url)
    pendientes = list(dict.fromkeys(rutas))
    for r in pendientes:
        if not ruta_permitida(r):
            raise ErrorCaptura(f"ruta fuera de la lista blanca: {r}")
    respuestas: dict[str, Any] = {}
    # Sin llaves: ni cabecera de autorización, ni cookies, ni redirecciones a otro sitio.
    with httpx.Client(base_url=base, timeout=TIMEOUT_S, follow_redirects=False, transport=transporte,
                      headers={"Accept": "application/json"}) as cliente:
        def una(ruta: str) -> None:
            if respuestas:
                dormir(pausa_s)
            respuestas[ruta] = pedir(cliente, ruta)
            if al_pedir:
                al_pedir(ruta, respuestas[ruta])

        for ruta in pendientes:
            una(ruta)
        if datos:
            if "/api/proyectos/" not in respuestas:
                una("/api/proyectos/")
            for pid in _ids_proyectos(respuestas["/api/proyectos/"]):
                for vista in VISTAS_DATOS:
                    ruta = f"/api/proyectos/{pid}/datos/?vista={vista}&limite={LIMITE_DATOS}"
                    if ruta not in respuestas:
                        una(ruta)
    ahora = ahora or (lambda: datetime.now(timezone.utc))
    return {"formato": FORMATO, "fecha": ahora().isoformat(timespec="seconds").replace("+00:00", "Z"),
            "base_url": base, "sha256": sha256_respuestas(respuestas), "respuestas": respuestas}


def escribir(documento: dict[str, Any], salida: Path) -> Path:
    destino = validar_salida(salida)
    destino.parent.mkdir(parents=True, exist_ok=True)
    temporal = destino.with_name(destino.name + ".tmp")
    temporal.write_text(json.dumps(documento, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(temporal, 0o600)
    temporal.replace(destino)
    return destino


def describir_peticion(ruta: str, resultado: dict[str, Any]) -> str:
    """Una línea de avance: «200 /api/geo/sitios/» o «sin respuesta (error de red) /api/...»."""
    estado = resultado.get("estado")
    return f"{estado} {ruta}" if estado is not None else f"sin respuesta (error de red) {ruta}"


def _rutas_del_banco(carpeta: Path) -> list[str]:
    from evaluacion.banco import cargar_banco
    from evaluacion.copia_api import rutas_requeridas

    return rutas_requeridas(cargar_banco(carpeta).preguntas)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluacion.capturar_api", description=AYUDA,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--salida", type=Path, required=True,
                        help="archivo de la copia (en evaluacion/datos/, en evaluacion/resultados/ o fuera del "
                             "repositorio)")
    parser.add_argument("--base-url",
                        help=f"API pública, sin «/api» ni barra final (por defecto {VARIABLE_URL} del .env)")
    parser.add_argument("--banco", type=Path, help="añade las rutas que citan las preguntas del banco")
    parser.add_argument("--ruta", action="append", default=[], help="ruta extra de la lista blanca (repetible)")
    parser.add_argument("--datos", action="store_true",
                        help=f"añade /api/proyectos/<id>/datos/ de cada proyecto y vista (límite {LIMITE_DATOS})")
    parser.add_argument("--pausa", type=float, default=1.0, help="segundos entre peticiones (por defecto 1)")
    a = parser.parse_args(argv)
    origen = "--base-url" if a.base_url is not None else f"{VARIABLE_URL} del .env"
    url = a.base_url if a.base_url is not None else os.environ.get(VARIABLE_URL, "")
    try:
        validar_salida(a.salida)
        if not url.strip() or url.strip() == "COMPLETAR":
            raise ErrorCaptura(f"falta {VARIABLE_URL}: pon la API pública (http o https, sin «/api» ni barra "
                               "final) en el bloque «Evaluación» del .env de la raíz, o pásala con --base-url")
        base = normalizar_base(url, origen)
        exigir_publica(base, origen)
        rutas = [*RUTAS_BASE, *(_rutas_del_banco(a.banco) if a.banco else []), *a.ruta]
        print(f"Se captura de {base} ({origen}).", file=sys.stderr)
        doc = capturar(base, rutas, datos=a.datos, pausa_s=a.pausa,
                       al_pedir=lambda r, x: print(f"  {describir_peticion(r, x)}", file=sys.stderr))
        exigir_respuestas(doc["respuestas"], base, origen)
        destino = escribir(doc, a.salida)
    except (ErrorCaptura, ValueError) as exc:
        print(f"No se pudo capturar la copia de la API: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(mensaje_error_so(exc, "Revisa la ruta de --salida y que tu usuario pueda escribir allí."), file=sys.stderr)
        return 2
    print(f"Copia de la API: {destino}\n  base_url {doc['base_url']} · {len(doc['respuestas'])} rutas · "
          f"sha256 {doc['sha256']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
