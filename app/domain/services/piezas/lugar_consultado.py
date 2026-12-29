"""Le dice al modelo qué lugar se consultó y, si el nombre es de varios y no hubo datos, que pregunte cuál.

Cuando se buscó un sitio, agrega al resultado `sitio_encontrado` (None si la herramienta no eligió entre
varios) y `total_coincidencias`. Los sitios se buscan con listar_sitios, que compara los nombres como las
demás herramientas. La búsqueda se acota por la vereda, el municipio o el departamento que traiga la consulta
cuando no hubo datos y, con datos, solo en las herramientas que filtran por ellos (consultar_mediciones y
consultar_promedio). Si el servidor de datos no respondió, no busca nada. Según lo que quede, agrega una nota:
`preguntar_cual` (la herramienta no eligió entre varios), `sin_datos_en_ninguno` (los consultó todos),
`repetir_con_numero` (el lugar deja uno solo) o `en_otro_lugar`
(el único sitio con ese nombre no está donde se pidió).

Decide por los campos del resultado, nunca por el texto de un error, y no repite los avisos de
`avisos_de_lugar`. De la consulta solo copia a las notas el nombre buscado; los lugares que nombran son los de
los datos. Va antes de resultados_compactos."""
import re
from typing import Any

from app.domain.services.piezas.avisos_de_lugar import pegado
from app.domain.services.piezas.turno import Ajuste
from app.domain.services.tool_registry import ToolRegistry

# Cómo recibe cada herramienta el nombre del sitio.
_ARGUMENTO = {"listar_sitios": "filtro", "consultar_mediciones": "sitio", "consultar_promedio": "sitio",
              "consultar_ultima_medicion": "sitio", "consultar_datos_campo": "sitio"}
# Las que resuelven el nombre a un solo sitio: el que traen en `sitio` es el que consultaron.
_DE_UN_SITIO = ("consultar_promedio", "consultar_ultima_medicion")
# Las que consultan solo los sitios del lugar que se les pide.
_FILTRAN_POR_LUGAR = ("consultar_mediciones", "consultar_promedio")
# «105», «el sitio 105», «sitio n° 105», «id 105» y «Sitio 105 (vereda, municipio)», el nombre que se le pone al
# que no tiene: el mismo. Es la regla del servidor de datos (mcp_server); una prueba compara las dos.
_POR_NUMERO = re.compile(
    r"(?:(?:el\s+)?sitio\s*)?(?:(?:n[uú]mero|nro\.?|n\.?\s*[°º]|no\.|#|id)\s*)?"
    r"([0-9]{1,9})"
    r"(?:\s*\(.*\))?", re.IGNORECASE)
_NIVELES = {"vereda": "una vereda", "municipio": "un municipio", "departamento": "un departamento"}
_INDICADOS = {"vereda": ("la vereda", "indicada"), "municipio": ("el municipio", "indicado"),
              "departamento": ("el departamento", "indicado")}
LUGAR_COMPLETO = "lugar_completo"  # la pone todo_el_lugar: ya se resolvió, no hay que elegir
_MAX_BUSQUEDA = 50  # lo más que entrega listar_sitios
_MAX_NOMBRE = 80  # lo que se copia del nombre buscado


class LugarConsultado(Ajuste):
    def __init__(self, tools: ToolRegistry, max_opciones: int) -> None:
        self._tools = tools
        self._max_opciones = max_opciones

    def ajustar(self, herramienta: str, resultado: dict[str, Any],
                argumentos: dict[str, Any] | None = None) -> dict[str, Any]:
        argumentos = argumentos or {}
        buscado = str(argumentos.get(_ARGUMENTO.get(herramienta)) or "").strip()
        # Con coordenadas se consulta el punto, no el nombre. `por_proyecto` no miró ningún sitio.
        # Sin respuesta del servidor, preguntarle otra vez solo haría esperar el plazo de nuevo.
        if (not buscado or argumentos.get("latitud") is not None or "por_proyecto" in resultado
                or LUGAR_COMPLETO in resultado
                or resultado.get("sin_respuesta")):
            return resultado
        numero = _POR_NUMERO.fullmatch(buscado)
        nombre = numero.group(1) if numero else buscado
        pedidos = {n: str(argumentos[n]).strip() for n in _NIVELES if str(argumentos.get(n) or "").strip()}
        sin_datos, ambiguo = _sin_datos(resultado), _ambiguo(resultado)
        # Con datos, los sitios son los que la herramienta consultó: acotados por el lugar solo si ella filtra
        # por él. Y por número, listar_sitios no acota: el lugar se compara aquí.
        acota = sin_datos or herramienta in _FILTRAN_POR_LUGAR
        niveles = pedidos if acota and not numero else {}
        sitios, total = self._buscar(herramienta, resultado, nombre, niveles)
        if sitios is None:  # la búsqueda se quedó sin respuesta
            return resultado
        fuera = bool(niveles) and not sitios  # allí no está ninguno
        if fuera:
            sitios, total = self._buscar(herramienta, resultado, nombre, {})
        if sitios is None:
            return resultado
        if numero:
            sitios = [s for s in sitios if str(s.get("id")) == str(int(numero.group(1)))]
            total = len(sitios)
        elif nivel := _nivel(buscado, sitios):
            return _lugar_completo(resultado, buscado, *nivel)
        if not sitios:  # no existe, o es un departamento: no hay lugar que nombrar
            return resultado

        consultado = resultado.get("sitio")
        if herramienta in _DE_UN_SITIO and isinstance(consultado, str):
            salida = {**resultado, "sitio_encontrado": consultado, "total_coincidencias": 1}
            el = [s for s in sitios if str(s.get("nombre")) == consultado]
            if len(el) == 1 and not _esta_en(el[0], pedidos):
                salida["en_otro_lugar"] = _donde_esta(el[0], pedidos)
            return salida

        encontrado = None if total > 1 and ambiguo else self._nombres(sitios, total)
        salida = {**resultado, "sitio_encontrado": encontrado, "total_coincidencias": total}
        if total == 1 and not _esta_en(sitios[0], pedidos):
            salida["en_otro_lugar"] = _donde_esta(sitios[0], pedidos)
        elif herramienta == "listar_sitios":
            return salida
        elif total > 1 and ambiguo:
            salida["preguntar_cual"] = self._pregunta(buscado, sitios, total, pedidos if fuera else {})
        elif total > 1 and sin_datos:
            salida["sin_datos_en_ninguno"] = _ninguno_tiene(buscado, sitios, total, pedidos if fuera else {})
        elif total == 1 and ambiguo and niveles:
            salida["repetir_con_numero"] = (
                f"Solo «{sitios[0].get('nombre')}» ({_lugar(sitios[0])}) cumple con lo pedido: no preguntes cuál "
                f"sitio. Repite la consulta con sitio={sitios[0].get('id')}.")
        return salida

    def _nombres(self, sitios: list[dict], total: int) -> str:
        nombres = sorted({str(s.get("nombre")) for s in sitios})
        # Los nombres que no caben son otros nombres; los registros que la búsqueda no entregó pueden llevar
        # el mismo nombre que los mostrados, así que se dicen aparte.
        texto = ", ".join(nombres[:self._max_opciones])
        if len(nombres) > self._max_opciones:
            texto += f" y {len(nombres) - self._max_opciones} más"
        if total > len(sitios):
            texto += f" (se muestran {len(sitios)} de {total} registros)"
        return texto

    def _buscar(self, herramienta: str, resultado: dict[str, Any], nombre: str,
                niveles: dict[str, str]) -> tuple[list[dict] | None, int]:
        """Los sitios y cuántos son; None si el servidor de datos no respondió."""
        if herramienta != "listar_sitios":  # su propio resultado ya viene acotado
            resultado = self._tools.call_tool("listar_sitios",
                                              {"filtro": nombre, "limite": _MAX_BUSQUEDA, **niveles})
        if resultado.get("sin_respuesta"):
            return None, 0
        sitios = resultado.get("sitios") or []
        return sitios, resultado.get("total_sitios", len(sitios))

    def _pregunta(self, buscado: str, sitios: list[dict], total: int,
                  fuera: dict[str, str]) -> dict[str, Any]:
        # Los registros con el mismo nombre, municipio y vereda no se distinguen: van en una sola opción.
        iguales = _por_nombre_y_lugar(sitios)
        repetidos = len(iguales) < len(sitios)
        # Primero uno de cada vereda y municipio: así las opciones se distinguen por el lugar.
        vistos: set[tuple] = set()
        primeros, demas = [], []
        for (_, *lugar), grupo in iguales.items():
            (demas if tuple(lugar) in vistos else primeros).append(grupo)
            vistos.add(tuple(lugar))
        elegidos = (primeros + demas)[:self._max_opciones]
        opciones = [{**({"numero": g[0].get("id")} if len(g) == 1 else {"numeros": [s.get("id") for s in g]}),
                     "nombre": g[0].get("nombre"),
                     **{c: g[0][c] for c in ("municipio", "vereda") if g[0].get(c)}}
                    for g in elegidos]
        cuantas = "esta opción" if len(opciones) == 1 else f"estas {len(opciones)} opciones"
        cubiertos = sum(len(g) for g in elegidos)
        if total > cubiertos:
            cuantas += f", que reúnen {cubiertos} de los {total} registros" if repetidos else f" de {total}"
        que = "registros" if repetidos else "lugares"
        return {"opciones": opciones,
                "nota": (f"{_ninguno_esta(fuera)}El nombre buscado, {_en_una_linea(buscado)}, corresponde a {total} "
                         f"{que} y no hay datos que mostrar. No elijas por tu cuenta: pregunta cuál quiere, con "
                         f"{cuantas}, distinguiéndolas por municipio, vereda o número.")}


def _ambiguo(resultado: dict[str, Any]) -> bool:
    """La herramienta no eligió entre varios."""
    return "candidatos" in resultado or "coincidencias" in resultado


def _sin_datos(resultado: dict[str, Any]) -> bool:
    """Sin datos por el nombre: vacío, o la herramienta no eligió entre varios. Un error por otra causa (un gas
    o una fecha que no valen) no trae ninguno de estos campos."""
    return bool(resultado.get("sin_datos") or resultado.get("total") == 0 or _ambiguo(resultado))


def _por_nombre_y_lugar(sitios: list[dict]) -> dict[tuple, list[dict]]:
    grupos: dict[tuple, list[dict]] = {}
    for sitio in sitios:
        clave = (pegado(sitio.get("nombre")), sitio.get("municipio"), sitio.get("vereda"))
        grupos.setdefault(clave, []).append(sitio)
    return grupos


def _esta_en(sitio: dict, pedidos: dict[str, str]) -> bool:
    """Compara como listar_sitios: basta con que el nombre pedido sea parte del registrado."""
    return all(pegado(valor) in pegado(sitio.get(nivel)) for nivel, valor in pedidos.items())


def _lugar(sitio: dict) -> str:
    return ", ".join(f"{nivel} {sitio[nivel]}" for nivel in _NIVELES if sitio.get(nivel))


def _los_indicados(pedidos: dict[str, str]) -> str:
    """Los niveles pedidos, sin sus valores."""
    if len(pedidos) == 1:
        return " ".join(_INDICADOS[next(iter(pedidos))])
    return " y ".join(_INDICADOS[nivel][0] for nivel in pedidos) + " indicados"


def _donde_esta(sitio: dict, pedidos: dict[str, str]) -> str:
    registrado = _lugar(sitio)
    donde = (f"Sus datos registran: {registrado}" if registrado else
             "Sus datos no registran vereda, municipio ni departamento")
    return f"«{sitio.get('nombre')}» no figura en {_los_indicados(pedidos)}. {donde}. Dilo así."


def _ninguno_esta(fuera: dict[str, str]) -> str:
    return f"Ninguno está en {_los_indicados(fuera)}: dilo. " if fuera else ""


def _ninguno_tiene(buscado: str, sitios: list[dict], total: int, fuera: dict[str, str]) -> str:
    que = "registros" if len(_por_nombre_y_lugar(sitios)) < len(sitios) else "sitios"
    return (f"{_ninguno_esta(fuera)}Ya se consultaron y ninguno de los {total} {que} con el nombre buscado, "
            f"{_en_una_linea(buscado)}, tiene datos para esta consulta: dilo así y no pidas elegir.")


def _en_una_linea(texto: str) -> str:
    """Lo que escribió quien consulta, para copiarlo en una nota: una línea, sin comillas y corto."""
    linea = " ".join(re.sub(r"[«»\"'“”]", "", texto).split())
    return linea if len(linea) <= _MAX_NOMBRE else linea[:_MAX_NOMBRE].rstrip() + "…"


def _nivel(buscado: str, sitios: list[dict]) -> tuple[str, str] | None:
    """El nivel y su nombre en los datos, si lo buscado es exactamente el de la vereda, el municipio o el
    departamento de algún sitio encontrado."""
    nombre = pegado(buscado)
    if not nombre:  # «!!!»: no tiene letras ni dígitos, y el vacío coincidiría con los niveles sin dato
        return None
    return next(((nivel, s[nivel]) for nivel in ("departamento", "municipio", "vereda")
                 for s in sitios if pegado(s.get(nivel)) == nombre), None)


def _lugar_completo(resultado: dict[str, Any], buscado: str, nivel: str, lugar: str) -> dict[str, Any]:
    """Un lugar se responde entero. Solo hace falta decirlo si la herramienta lo tomó por un sitio y no
    pudo elegir."""
    if not _ambiguo(resultado):
        return resultado
    return {**resultado, "lugar_no_es_sitio": (
        f"El nombre buscado, {_en_una_linea(buscado)}, es {_NIVELES[nivel]}, no un sitio: no preguntes cuál sitio. "
        f"Responde por todo el lugar: llama consultar_mediciones con {nivel}='{lugar}' y sin el parámetro sitio.")}
