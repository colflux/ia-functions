"""Cliente sobre la API pública, ya desplegada, de colflux-backend-ia.
Solo consume endpoints GET existentes — no toca ese repositorio ni su base
de datos."""

import json
import math
import re
import threading
import time
from concurrent.futures import Future
from http.cookiejar import CookieJar, DefaultCookiePolicy

import httpx

from mcp_server.config import BACKEND_API_BASE_URL, MCP_CACHE_SEGUNDOS
from mcp_server.texto import ANTES_DEL_NUMERO, DESPUES_DEL_NUMERO, en_cifras, normalizar

GASES = {"CO2", "CH4", "N2O"}

# ── Conexión ──────────────────────────────────────────────────────────────

# Por debajo de los 75 s a los que nginx cierra por defecto una conexión ociosa.
_SEGUNDOS_CONEXION_OCIOSA = 60
# La conexión reutilizada se cerró justo al usarla: no llegó respuesta.
_CONEXION_CERRADA = (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError)

_cliente: httpx.Client | None = None
_cliente_base = ""
_candado_cliente = threading.Lock()


def _nuevo_cliente() -> httpx.Client:
    # Sin cookies: la conexión la comparten todas las personas.
    return httpx.Client(base_url=BACKEND_API_BASE_URL, timeout=30,
                        cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])),
                        limits=httpx.Limits(keepalive_expiry=_SEGUNDOS_CONEXION_OCIOSA))


def _cliente_compartido() -> httpx.Client:
    global _cliente, _cliente_base
    with _candado_cliente:
        if _cliente is None or _cliente_base != BACKEND_API_BASE_URL:
            _cliente, _cliente_base = _nuevo_cliente(), BACKEND_API_BASE_URL
        return _cliente


def _pedir(path: str, params: dict | None = None) -> httpx.Response:
    params = {k: v for k, v in (params or {}).items() if v is not None}
    try:
        response = _cliente_compartido().get(path, params=params)
    except _CONEXION_CERRADA:
        # Solo hay GET, así que repetir es seguro. Con un cliente nuevo, porque
        # las demás conexiones guardadas pueden estar igual de cerradas.
        with _nuevo_cliente() as client:
            response = client.get(path, params=params)
    response.raise_for_status()
    return response


def _get(path: str, params: dict | None = None) -> dict:
    return _pedir(path, params).json()


# ── Caché ─────────────────────────────────────────────────────────────────
# Solo para la lista de sitios y los resúmenes: son públicos e iguales para
# todos. Nada que dependa de una persona o de una sesión debe pasar por aquí.
# Se guarda el cuerpo sin interpretar, así cada quien recibe su propia copia.

_MAX_ENTRADAS = 256  # los filtros los elige el modelo: que no crezca sin fin

_guardadas: dict[tuple, tuple[float, bytes]] = {}  # clave → (vence, cuerpo)
_en_curso: dict[tuple, Future] = {}
_candado_cache = threading.Lock()


def limpiar_cache() -> None:
    with _candado_cache:
        _guardadas.clear()


def _es_valida(data) -> bool:
    """Tiene la forma de GeoJSON que se espera; si no, no vale la pena guardarla."""
    features = data.get("features") if isinstance(data, dict) else None
    return isinstance(features, list) and all(
        isinstance(f, dict) and isinstance(f.get("properties"), dict) for f in features)


def _guardar(clave: tuple, vence: float, cuerpo: bytes) -> None:
    """Se llama con _candado_cache tomado."""
    ahora = time.monotonic()
    for vieja in [k for k, (v, _) in _guardadas.items() if v <= ahora]:
        del _guardadas[vieja]
    _guardadas.pop(clave, None)
    while len(_guardadas) >= _MAX_ENTRADAS:
        del _guardadas[next(iter(_guardadas))]
    _guardadas[clave] = (vence, cuerpo)


def _get_con_cache(path: str, params: dict | None = None) -> dict:
    """Como _get, guardando la respuesta MCP_CACHE_SEGUNDOS. Si varios hilos piden
    lo mismo a la vez, uno descarga y los demás esperan su resultado (o su error)."""
    if MCP_CACHE_SEGUNDOS <= 0:
        return _get(path, params)
    clave = (BACKEND_API_BASE_URL, path,
             tuple(sorted((k, str(v)) for k, v in (params or {}).items() if v is not None)))
    with _candado_cache:
        guardada = _guardadas.get(clave)
        if guardada and time.monotonic() < guardada[0]:
            return json.loads(guardada[1])
        descarga = _en_curso.get(clave)
        primero = descarga is None
        if primero:
            descarga = _en_curso[clave] = Future()
    if not primero:
        return json.loads(descarga.result())
    try:
        vence = time.monotonic() + MCP_CACHE_SEGUNDOS
        response = _pedir(path, params)
        data = response.json()
    except BaseException as error:
        with _candado_cache:
            del _en_curso[clave]
        descarga.set_exception(error)
        raise
    with _candado_cache:
        del _en_curso[clave]
        if _es_valida(data):
            _guardar(clave, vence, response.content)
    descarga.set_result(response.content)
    return data


def get_sitios(filtro: str | None = None) -> list[dict]:
    data = _get_con_cache("/api/geo/sitios/")
    features = data.get("features", [])
    # «sitio #105» no es parte de ningún nombre: se busca por id. Las cifras solas siguen buscando en el nombre.
    numero = None if str(filtro or "").strip().isdigit() else numero_de_sitio(filtro)
    por_id = [f for f in features if numero is not None and f.get("properties", {}).get("id") == numero]
    if por_id:
        features, filtro = por_id, None
    sitios = []
    for feature in features:
        props = feature.get("properties", {})
        nombre = (props.get("nombre") or "").strip()
        vereda = props.get("vereda") or ""
        municipio = props.get("municipio") or ""
        if not nombre:
            partes = ", ".join(p for p in (vereda, municipio) if p)
            nombre = "Sitio %s%s" % (props.get("id"), " (" + partes + ")" if partes else "")
        if filtro and normalizar(filtro) not in normalizar(" ".join([nombre, vereda, municipio])):
            continue
        lon, lat = feature.get("geometry", {}).get("coordinates", [None, None])
        sitios.append({
            "id": props.get("id"),
            "nombre": nombre,
            "vereda": vereda or None,
            "municipio": municipio or None,
            "departamento": props.get("departamento") or None,
            "latitud": lat,
            "longitud": lon,
        })
    return sitios


# «105», «el sitio 105», «sitio n° 105», «id 105» y «Sitio 254 (vereda, municipio)», el nombre que se le
# arma al sitio que no tiene. Un número dentro de otro nombre («Parcela 2») no es un id.
_SOLO_NUMERO = re.compile(ANTES_DEL_NUMERO + r"([0-9]{1,9})" + DESPUES_DEL_NUMERO, re.IGNORECASE)
_EL_NIVEL = {"vereda": "la vereda", "municipio": "el municipio", "departamento": "el departamento"}


def numero_de_sitio(texto) -> int | None:
    """El id, solo si todo lo buscado es el número de un sitio."""
    m = _SOLO_NUMERO.fullmatch(str(texto or "").strip())
    return int(m.group(1)) if m else None


def filtrar_por_lugar(sitios: list[dict], nombre, lugar: dict[str, str]) -> tuple[list[dict], dict | None]:
    """De los sitios encontrados, los que están en la vereda, el municipio y el departamento que
    lleguen. Devuelve (sitios, error): si no queda ninguno, no se responde con los de otro lugar."""
    pedidos = {nivel: str(valor).strip() for nivel, valor in lugar.items() if normalizar(valor)}
    alli = [s for s in sitios
            if all(normalizar(valor) in normalizar(s.get(nivel)) for nivel, valor in pedidos.items())]
    if alli:
        return alli, None
    donde = " y ".join(f"{_EL_NIVEL[nivel]} {valor}" for nivel, valor in pedidos.items())
    return [], {
        "error": f"No hay un sitio con el nombre o número «{nombre}» en {donde}.",
        # lugar_consultado lo lee como «no se eligió ningún sitio» y busca dónde sí lo hay.
        "coincidencias": 0,
        "sugerencia": ("Dilo así y no respondas con datos de un sitio de otro lugar. Usa listar_sitios "
                       "para ver dónde está."),
    }


def resolve_sitio(nombre: str, lugar: dict[str, str] | None = None) -> tuple[dict | None, dict | None]:
    """Busca un sitio por nombre parcial o por número, dentro del lugar si se indica.
    Devuelve (sitio, error)."""
    if not nombre:
        return None, None
    nombre = en_cifras(nombre)
    numero = numero_de_sitio(nombre)
    if numero is None:
        matches = get_sitios(filtro=nombre)
        no_existe = f"No hay ningún sitio cuyo nombre contenga '{nombre}'."
    else:
        matches = [s for s in get_sitios() if s["id"] == numero]
        no_existe = f"No hay ningún sitio con el número {numero}."
    if not matches:
        return None, {"error": no_existe,
                      "sugerencia": "Usa listar_sitios para ver los nombres disponibles."}
    matches, error = filtrar_por_lugar(matches, nombre, lugar or {})
    if error:
        return None, error
    if len(matches) > 1:
        return None, {
            "error": f"'{nombre}' coincide con varios sitios.",
            "candidatos": [{"id": s["id"], "nombre": s["nombre"]} for s in matches],
        }
    return matches[0], None


def get_resumen(nivel: str, gas: str | None = None, desde: str | None = None,
                hasta: str | None = None, sitio: int | None = None,
                categoria: str | None = None) -> dict:
    return _get_con_cache("/api/geo/resumen/", {"nivel": nivel, "gas": gas, "desde": desde, "hasta": hasta, "sitio": sitio, "categoria": categoria})


def get_series(gas: str | None = None, desde: str | None = None,
                hasta: str | None = None, sitio: int | None = None) -> list[dict]:
    data = _get("/api/geo/series/", {"gas": gas, "desde": desde, "hasta": hasta, "sitio": sitio})
    return data.get("resultados", [])


def buscar_feature(resumen: dict, sitio_id: int) -> dict | None:
    """Selecciona del resumen el feature del sitio pedido, en vez de asumir que
    viene primero: al consultar por otros niveles el resumen agrupa varios
    sitios, y el orden no está garantizado."""
    for f in resumen.get("features", []):
        if f.get("properties", {}).get("id") == sitio_id:
            return f["properties"]
    return None


VISTAS_DATOS = ("submuestra_gei", "unidad_muestreo", "clima", "mom", "cos", "biomasa")


def get_proyectos() -> list[dict]:
    """Proyectos con su id y su nombre, desde /api/proyectos/."""
    data = _get("/api/proyectos/")
    filas = data if isinstance(data, list) else data.get("results", [])
    return [{"id": p.get("id"), "nombre": (p.get("nombre") or "").strip()} for p in filas]


def resolve_proyecto(nombre: str) -> tuple[dict | None, dict | None]:
    """Busca un proyecto por nombre parcial o por id. Devuelve (proyecto, error)."""
    proyectos = get_proyectos()
    texto = str(nombre or "").strip()
    if texto.isdigit():
        por_id = [p for p in proyectos if p["id"] == int(texto)]
        if por_id:
            return por_id[0], None
    coincidencias = [p for p in proyectos if texto.lower() in p["nombre"].lower()]
    if not coincidencias:
        return None, {"error": "No encontré ese proyecto.", "proyectos": proyectos}
    return coincidencias[0], None


def get_datos(proyecto_id: int, vista: str, limite: int = 5, offset: int = 0,
              sitio: int | None = None, filtros: dict | None = None) -> dict:
    """Filas de una vista de datos de un proyecto, vía /api/proyectos/<id>/datos/.
    filtros es un diccionario con claves Modelo.campo que el backend aplica como
    coincidencia parcial; sirve también para fechas (2021-10-05 o 2021-10)."""
    params = {"vista": vista, "limite": limite, "offset": offset, "sitio": sitio}
    if filtros:
        params["filtros"] = json.dumps(filtros, ensure_ascii=False)
    return _get(f"/api/proyectos/{proyecto_id}/datos/", params)


def distancia_km(latitud: float, longitud: float, otra_latitud: float, otra_longitud: float) -> float:
    """Distancia aproximada en kilómetros: un grado de latitud son 111 km, y uno
    de longitud son 111 km por el coseno de la latitud. A la escala de
    Colombia el error es despreciable y evita depender de otra librería."""
    dy = (otra_latitud - latitud) * 111.0
    dx = (otra_longitud - longitud) * 111.0 * math.cos(math.radians(latitud))
    # Cuatro decimales (0,1 m): con dos, 16 m y 6 m quedaban iguales.
    return round(math.hypot(dx, dy), 4)


def sitios_cerca(latitud: float, longitud: float, limite: int = 5) -> list[dict]:
    """Los sitios más cercanos a un punto, ordenados por distancia.

    Sin los que no tienen coordenadas: no se sabe a qué distancia están."""
    salida = []
    for item in get_sitios():
        if item["latitud"] is None or item["longitud"] is None:
            continue
        salida.append(dict(item, distancia_km=distancia_km(latitud, longitud, item["latitud"], item["longitud"])))
    salida.sort(key=lambda x: x["distancia_km"])
    return salida[:limite]


def get_geo_ids() -> list[dict]:
    """Ids de vereda, municipio y departamento de cada sitio.

    El endpoint de sitios solo trae los nombres, pero los filtros del backend
    piden ids: salen del resumen por sitio."""
    return [f.get("properties", {}) for f in get_resumen("sitio").get("features", [])]


def get_mediciones(gas: str | None = None, desde: str | None = None,
                   hasta: str | None = None, sitio: int | None = None,
                   vereda: int | None = None, municipio: int | None = None,
                   departamento: int | None = None) -> list[dict]:
    """Mediciones individuales, sin agregar. Cada una conserva su unidad."""
    data = _get("/api/geo/series/", {"gas": gas, "desde": desde, "hasta": hasta,
                                     "sitio": sitio, "vereda": vereda,
                                     "municipio": municipio, "departamento": departamento})
    return data.get("resultados", [])
