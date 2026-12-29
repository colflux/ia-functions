"""Los lugares que hay detrás de un nombre de sitio.

Un lugar puede tener decenas de registros en la misma coordenada («lagunaseca» son 26) o repartidos en puntos a
kilómetros. Lo definen el nombre y el municipio, no la distancia: un páramo es más grande que cualquier radio. Se
calcula con lo que haya hoy en la plataforma y sin tope de registros."""
from collections import Counter

from mcp_server import backend_client
from mcp_server.backend_client import GASES
from mcp_server.geografia import NIVELES, nivel_de
from mcp_server.texto import nombre_y_parque, normalizar
from mcp_server.tools.mediciones_gei import RADIO_CERCANOS_M
from mcp_server.tools.sitios import _ids_con_mediciones

# Un GPS de mano se corre más de los 10 m de «en el punto».
RADIO_PUNTO_M = RADIO_CERCANOS_M
# Solo para los registros sin municipio: hasta dónde se toman como del lugar con su mismo nombre. Hoy los que son del
# mismo lugar están a 3 km o menos, y los que no, a más de 170.
MUY_LEJOS_KM = 20
_NO_ES_NOMBRE = ("PNN",)  # hay sitios con «PNN» de vereda


def _comun(valores) -> str | None:
    """El valor más repetido entre los que hay, sin contar los vacíos."""
    conteo = Counter(v for v in valores if v and v not in _NO_ES_NOMBRE)
    return conteo.most_common(1)[0][0] if conteo else None


def _a_km(uno: list[dict], otro: list[dict]) -> float:
    """Distancia entre dos puntos, por el primer registro de cada uno."""
    return backend_client.distancia_km(uno[0]["latitud"], uno[0]["longitud"], otro[0]["latitud"], otro[0]["longitud"])


def _en_puntos(sitios: list[dict]) -> list[list[dict]]:
    """Junta los registros que están en el mismo punto, aunque el nombre no sea idéntico."""
    puntos: list[list[dict]] = []
    for sitio in sitios:
        punto = next((p for p in puntos if _a_km(p, [sitio]) * 1000 <= RADIO_PUNTO_M), None)
        if punto is None:
            puntos.append([sitio])
        else:
            punto.append(sitio)
    return puntos


def _en_lugares(puntos: list[list[dict]]) -> list[list[list[dict]]]:
    """Junta los puntos con el mismo nombre y municipio. El que no trae municipio va con el más cercano de su nombre;
    si todos quedan muy lejos, es otro lugar."""
    lugares: dict[tuple[str, str], list[list[dict]]] = {}
    sueltos: dict[str, list[list[dict]]] = {}
    for punto in puntos:
        nombre = normalizar(_comun(nombre_y_parque(s["nombre"])[0] for s in punto))
        municipio = normalizar(_comun(s.get("municipio") for s in punto))
        if municipio:
            lugares.setdefault((nombre, municipio), []).append(punto)
        else:
            sueltos.setdefault(nombre, []).append(punto)
    juntos = list(lugares.values())
    for nombre, pendientes in sueltos.items():
        suyos = [lugar for (n, _), lugar in lugares.items() if n == nombre]
        # De cada pendiente, el lugar más cercano hasta ahora: se actualiza con cada punto que entra a uno.
        cerca = {i: min(((_a_km(p, q), n) for n, lugar in enumerate(suyos) for q in lugar), default=(float("inf"), 0))
                 for i, p in enumerate(pendientes)}
        while cerca:
            i = min(cerca, key=lambda x: cerca[x][0])
            km, n = cerca.pop(i)
            if km > MUY_LEJOS_KM:
                n = len(suyos)
                suyos.append([])
                juntos.append(suyos[n])
            suyos[n].append(pendientes[i])
            for otro in cerca:
                cerca[otro] = min(cerca[otro], (_a_km(pendientes[otro], pendientes[i]), n))
    return juntos


def _lugar(puntos: list[list[dict]], con_datos: set | None) -> dict:
    sitios = [s for punto in puntos for s in punto]
    cortos = [nombre_y_parque(s["nombre"]) for s in sitios]

    def con_mediciones(suyos: list[dict]) -> int | None:
        return None if con_datos is None else sum(s["id"] in con_datos for s in suyos)

    return {"nombre": _comun(n for n, _ in cortos), "parque": _comun(p for _, p in cortos),
            **{nivel: _comun(s.get(nivel) for s in sitios) for nivel in NIVELES},
            "registros": len(sitios), "con_mediciones": con_mediciones(sitios),
            "puntos": [{"latitud": p[0]["latitud"], "longitud": p[0]["longitud"], "ids": [s["id"] for s in p],
                        "con_mediciones": con_mediciones(p)} for p in puntos]}


def _es_de_otra(punto: list[dict], vereda: str) -> bool:
    """El punto registra vereda y no es esa. El que no la registra se queda: es del mismo lugar."""
    suyas = [normalizar(s["vereda"]) for s in punto if s.get("vereda")]
    return bool(suyas) and not any(vereda in v for v in suyas)


def agrupar_sitios(nombre: str, gas: str = "", vereda: str = "", municipio: str = "", departamento: str = "") -> dict:
    """Los lugares con ese nombre, de más a menos registros, con sus puntos y cuántos registros tienen mediciones (del
    gas, si se indica). Con vereda, municipio o departamento, solo los lugares con algún registro ahí: los demás del
    mismo lugar pueden no traer ese dato."""
    if not normalizar(nombre) or nivel_de(nombre):  # «Guatavita» es un municipio, no un sitio
        return {"total_registros": 0, "sin_coordenadas": 0, "lugares": []}
    sitios = backend_client.get_sitios(nombre)
    ubicados = [s for s in sitios if s["latitud"] is not None and s["longitud"] is not None]
    lugares = _en_lugares(_en_puntos(ubicados))
    pedidos = {n: normalizar(v) for n, v in (("vereda", vereda), ("municipio", municipio),
                                             ("departamento", departamento)) if normalizar(v)}
    lugares = [lugar for lugar in lugares
               if all(any(v in normalizar(s.get(n)) for p in lugar for s in p) for n, v in pedidos.items())]
    if "vereda" in pedidos:
        lugares = [[p for p in lugar if not _es_de_otra(p, pedidos["vereda"])] for lugar in lugares]
    gas = (gas or "").strip().upper()
    con_datos = _ids_con_mediciones((gas,) if gas in GASES else GASES)
    return {"total_registros": len(sitios), "sin_coordenadas": len(sitios) - len(ubicados),
            "lugares": sorted((_lugar(lugar, con_datos) for lugar in lugares), key=lambda x: -x["registros"])}
