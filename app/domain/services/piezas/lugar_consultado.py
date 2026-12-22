"""Le dice al modelo qué lugar se consultó y, si el nombre es de varios y no hubo datos, que pregunte cuál.

Cuando se buscó un sitio, agrega al resultado `sitio_encontrado` (None si no quedó en ninguno) y
`total_coincidencias`. Sin datos, la búsqueda se acota por la vereda, el municipio o el departamento que
traiga la consulta: si queda un solo sitio, pide repetirla con su número. Los sitios se buscan con listar_sitios, que compara los nombres como las demás
herramientas. Decide por los campos del resultado, nunca por el texto de un error, y no repite los avisos
de `avisos_de_lugar`. Va antes de resultados_compactos."""
import re
from typing import Any

from app.domain.services.piezas.avisos_de_lugar import _pegado
from app.domain.services.piezas.turno import Ajuste
from app.domain.services.tool_registry import ToolRegistry

# Cómo recibe cada herramienta el nombre del sitio.
_ARGUMENTO = {"listar_sitios": "filtro", "consultar_mediciones": "sitio", "consultar_promedio": "sitio",
              "consultar_ultima_medicion": "sitio", "consultar_datos_campo": "sitio"}
# Las que resuelven el nombre a un solo sitio: el que traen en `sitio` es el que consultaron.
_DE_UN_SITIO = ("consultar_promedio", "consultar_ultima_medicion")
# «105», «sitio 105» y «Sitio 105 (vereda, municipio)», el nombre que se le pone al que no tiene: el mismo.
_POR_NUMERO = re.compile(r"(?:sitio\s*)?(\d+)(?:\s*\(.*\))?", re.IGNORECASE)
_NIVELES = {"vereda": "una vereda", "municipio": "un municipio", "departamento": "un departamento"}
_MAX_BUSQUEDA = 50  # lo más que entrega listar_sitios


class LugarConsultado(Ajuste):
    def __init__(self, tools: ToolRegistry, max_opciones: int) -> None:
        self._tools = tools
        self._max_opciones = max_opciones

    def ajustar(self, herramienta: str, resultado: dict[str, Any],
                argumentos: dict[str, Any] | None = None) -> dict[str, Any]:
        argumentos = argumentos or {}
        buscado = str(argumentos.get(_ARGUMENTO.get(herramienta)) or "").strip()
        # Con coordenadas se consulta el punto, no el nombre. `por_proyecto` no miró ningún sitio.
        if not buscado or argumentos.get("latitud") is not None or "por_proyecto" in resultado:
            return resultado
        numero = _POR_NUMERO.fullmatch(buscado)
        nombre = numero.group(1) if numero else buscado
        sin_datos = _sin_datos(resultado)
        # Con datos, los sitios son los que la herramienta sumó, aunque no haya mirado el municipio.
        niveles = {n: str(argumentos[n]).strip() for n in _NIVELES
                   if sin_datos and str(argumentos.get(n) or "").strip()}
        sitios, total = self._buscar(herramienta, resultado, nombre, niveles)
        fuera = ""  # los niveles pedidos, si allí no está ninguno
        if niveles and not sitios:
            fuera = _como_argumentos(niveles)
            sitios, total = self._buscar(herramienta, resultado, nombre, {})
        if numero:
            sitios = [s for s in sitios if str(s.get("id")) == str(int(numero.group(1)))]
            total = len(sitios)
        elif nivel := _nivel(buscado, sitios):
            return _lugar_completo(resultado, buscado, nivel)
        if not sitios:  # no existe, o es un departamento: no hay lugar que nombrar
            return resultado

        consultado = resultado.get("sitio")
        if herramienta in _DE_UN_SITIO and isinstance(consultado, str):
            return {**resultado, "sitio_encontrado": consultado, "total_coincidencias": 1}
        nombres = sorted({str(s.get("nombre")) for s in sitios})
        encontrado = None if total > 1 and sin_datos else ", ".join(nombres[:self._max_opciones])
        salida = {**resultado, "sitio_encontrado": encontrado, "total_coincidencias": total}
        if total > 1 and sin_datos and herramienta != "listar_sitios":
            salida["preguntar_cual"] = self._pregunta(buscado, sitios, total, fuera)
        elif total == 1 and niveles and not fuera and herramienta != "listar_sitios":
            salida["repetir_con_numero"] = (
                f"Con {_como_argumentos(niveles)} solo queda «{nombres[0]}»: no preguntes cuál sitio. Repite la "
                f"consulta con sitio={sitios[0].get('id')}.")
        return salida

    def _buscar(self, herramienta: str, resultado: dict[str, Any], nombre: str,
                niveles: dict[str, str]) -> tuple[list[dict], int]:
        if herramienta != "listar_sitios":  # su propio resultado ya viene acotado
            resultado = self._tools.call_tool("listar_sitios",
                                              {"filtro": nombre, "limite": _MAX_BUSQUEDA, **niveles})
        sitios = resultado.get("sitios") or []
        return sitios, resultado.get("total_sitios", len(sitios))

    def _pregunta(self, buscado: str, sitios: list[dict], total: int, fuera: str) -> dict[str, Any]:
        # Primero uno de cada vereda y municipio: así las opciones se distinguen por el lugar.
        vistos: set[tuple] = set()
        primeros, demas = [], []
        for sitio in sitios:
            lugar = (sitio.get("municipio"), sitio.get("vereda"))
            (demas if lugar in vistos else primeros).append(sitio)
            vistos.add(lugar)
        opciones = [{"numero": s.get("id"), "nombre": s.get("nombre"),
                     **{c: s[c] for c in ("municipio", "vereda") if s.get(c)}}
                    for s in (primeros + demas)[:self._max_opciones]]
        cuantas = f"estas {len(opciones)} opciones" + (f" de {total}" if total > len(opciones) else "")
        ninguno = f"Ninguno está en {fuera}: dilo. " if fuera else ""
        return {"opciones": opciones,
                "nota": (f"{ninguno}«{buscado}» corresponde a {total} lugares y no hay datos que mostrar. No elijas por tu "
                         f"cuenta: pregunta cuál quiere, con {cuantas}, distinguiéndolas por municipio, vereda o "
                         "número.")}


def _sin_datos(resultado: dict[str, Any]) -> bool:
    """Sin datos por el nombre: vacío, o la herramienta no eligió entre varios. Un error por otra causa (un gas
    o una fecha que no valen) no trae ninguno de estos campos."""
    return bool(resultado.get("sin_datos") or resultado.get("total") == 0
                or "candidatos" in resultado or "coincidencias" in resultado)


def _como_argumentos(niveles: dict[str, str]) -> str:
    return ", ".join(f"{nivel}='{valor}'" for nivel, valor in niveles.items())


def _nivel(buscado: str, sitios: list[dict]) -> str | None:
    """El nivel, si lo buscado es exactamente el nombre de la vereda, el municipio o el departamento de algún
    sitio encontrado."""
    nombre = _pegado(buscado)
    return next((nivel for nivel in ("departamento", "municipio", "vereda")
                 if any(_pegado(s.get(nivel)) == nombre for s in sitios)), None)


def _lugar_completo(resultado: dict[str, Any], buscado: str, nivel: str) -> dict[str, Any]:
    """Un lugar se responde entero. Solo hace falta decirlo si la herramienta lo tomó por un sitio y no
    pudo elegir."""
    if not ("candidatos" in resultado or "coincidencias" in resultado):
        return resultado
    return {**resultado, "lugar_no_es_sitio": (
        f"«{buscado}» es {_NIVELES[nivel]}, no un sitio: no preguntes cuál sitio. Responde por todo el lugar: llama "
        f"consultar_mediciones con {nivel}='{buscado}' y sin el parámetro sitio.")}
