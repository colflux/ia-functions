"""Un nombre de sitio se responde por lugares y no por registros.

«lagunaseca» son 26 registros en la misma coordenada, y consultar_mediciones no suma más de seis: el chat le pedía a la
persona elegir entre códigos que no le dicen nada. El servidor de datos junta los registros por nombre y municipio
(agrupar_sitios), con lo que haya hoy en la plataforma, y aquí se decide:

- un solo lugar, o uno solo con mediciones: se consulta entero, con todos sus puntos, y quien quiera un sitio lo pide
  después;
- varios lugares con mediciones: se pregunta cuál, con su nombre, su parque y su municipio, nunca con códigos. Si la
  persona pide todos, se consultan juntos y el resultado dice qué es de cada uno.

Con menos de `min_registros` no hace nada: la herramienta ya los suma. Al registrar una medición tampoco: hay que saber
de qué sitio es. Va antes de `lugar_consultado`, que atiende lo que aquí no se resuelve."""
import math
import re
from dataclasses import dataclass
from typing import Any

from app.domain.services.piezas.avisos_de_lugar import pegado
from app.domain.services.piezas.dictado import plano
from app.domain.services.piezas.lugar_consultado import _POR_NUMERO, LUGAR_COMPLETO, _en_una_linea
from app.domain.services.piezas.turno import Ajuste, Turno, clave_consulta
from app.domain.services.tool_registry import ToolRegistry

MEDICIONES, SITIOS, AGRUPAR = "consultar_mediciones", "listar_sitios", "agrupar_sitios"
_DE_UN_SITIO = ("consultar_ultima_medicion", "consultar_promedio")
_NIVELES = ("vereda", "municipio", "departamento")
_MAX_BUSQUEDA = 50  # lo más que entrega listar_sitios
_CERCA_M = 52       # el radio de un punto en agrupar_sitios (50 m) y lo que se corre al escribirlo con 5 decimales
_TODOS = re.compile(r"\b(?:todos|ambos|juntos|los (?:dos|tres|cuatro|cinco))\b")
_UN_LUGAR = "Dilo así, un lugar con varios sitios registrados, y nunca «un solo sitio»."
CIERRE = "Si necesitas un sitio específico, dime cuál."


@dataclass(frozen=True)
class _Consultado:
    """Los lugares que se consultaron, para contar el resultado por lugares."""
    lugares: tuple[dict, ...]
    nombres: tuple[str, ...]


class TodoElLugar(Ajuste):
    def __init__(self, tools: ToolRegistry, min_registros: int, max_opciones: int) -> None:
        self._tools = tools
        self._min_registros = min_registros
        self._max_opciones = max_opciones

    def revisar_argumentos(self, turno: Turno, herramienta: str,
                           argumentos: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        buscado = str(argumentos.get("sitio") or "").strip()
        if herramienta != MEDICIONES or not buscado:
            return argumentos, None
        if re.search(r"\d", buscado):
            return self._uno_en_particular(buscado, argumentos)
        encontrado = self._lugares(buscado, argumentos)
        if not encontrado:
            return argumentos, None
        lugares, sin_coordenadas = encontrado
        con_datos = _con_mediciones(lugares)
        clave = clave_consulta(herramienta, argumentos)
        por_nombre = {k: v for k, v in argumentos.items() if k not in ("latitud", "longitud", "radio_m", *_NIVELES)}
        if len(con_datos) > 1 and not _TODOS.search(plano(turno.texto)):
            turno.lugares_por_nombre[clave] = self._preguntar_cual(buscado, con_datos)
            # Sin el municipio: los registros que no lo traen quedarían por fuera, y sumaría solo unos pocos.
            return por_nombre, "Ese nombre está en varios lugares."
        elegidos = con_datos or lugares[:1]
        consultado = _Consultado(tuple(elegidos), tuple(_nombrar(buscado, elegidos)))
        turno.lugares_por_nombre[clave] = consultado
        ids = [str(i) for lugar in elegidos for punto in lugar["puntos"] for i in punto["ids"]]
        return ({**por_nombre, "sitio": ",".join(ids)},
                _aviso(consultado, len(lugares) - len(elegidos), bool(con_datos), sin_coordenadas))

    def ajustar_en_turno(self, turno: Turno, herramienta: str, resultado: dict[str, Any],
                         argumentos: dict[str, Any] | None = None) -> dict[str, Any]:
        argumentos = argumentos or {}
        if resultado.get("sin_respuesta"):
            return resultado
        if herramienta == MEDICIONES:
            anotado = turno.lugares_por_nombre.get(clave_consulta(herramienta, argumentos))
            if isinstance(anotado, dict):
                return {LUGAR_COMPLETO: False, "preguntar_lugar": anotado}
            return _por_lugares(resultado, anotado) if anotado and "error" not in resultado else resultado
        if herramienta == SITIOS:
            buscado = str(argumentos.get("filtro") or "").strip()
        elif herramienta in _DE_UN_SITIO and "candidatos" in resultado \
                and (argumentos.get("categoria") or "flujos") == "flujos":
            buscado = str(argumentos.get("sitio") or "").strip()
        else:
            return resultado
        if not buscado or re.search(r"\d", buscado) or argumentos.get("latitud") is not None:
            return resultado
        encontrado = self._lugares(buscado, argumentos)
        if not encontrado:
            return resultado
        lugares, _ = encontrado
        limpio = {k: v for k, v in resultado.items() if k not in ("error", "candidatos")}
        if herramienta == SITIOS and len(lugares) == 1:
            # Los registros de un solo lugar no dicen nada más, y contaba «10 sin municipio» con solo una muestra.
            limpio = {k: v for k, v in limpio.items()
                      if k not in ("sitios", "mostrados", "resumen", "registros_con_ese_nombre")}
        con_datos = _con_mediciones(lugares)
        if herramienta != SITIOS and len(con_datos) > 1:
            return {**limpio, LUGAR_COMPLETO: False, "preguntar_lugar": self._preguntar_cual(buscado, con_datos)}
        if len(lugares) > 1:
            opciones = _nombrar(buscado, lugares)[:self._max_opciones]
            nota = (f"Los registros con ese nombre están en {len(lugares)} lugares: {'; '.join(opciones)}"
                    f"{'; y otros' if len(opciones) < len(lugares) else ''}.")
        else:
            nota = f"{_nombrar(buscado, lugares)[0]} es un lugar con {_tamano(lugares[0])}. {_UN_LUGAR}"
        return {**limpio, LUGAR_COMPLETO: (
            f"{nota} No presentes los registros como lugares distintos, no nombres sus códigos ni preguntes cuál de "
            f"ellos. Si piden sus mediciones de un gas, llama {MEDICIONES} con ese gas y "
            f"sitio='{_en_una_linea(buscado)}': consulta el lugar entero, con las más recientes primero.")}

    def _uno_en_particular(self, buscado: str, argumentos: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        """«lagunaseca 10»: un registro, por su nombre, si es de los que tienen muchos."""
        if _POR_NUMERO.fullmatch(buscado) or argumentos.get("latitud") is not None:
            return argumentos, None
        niveles = {n: argumentos[n] for n in _NIVELES if argumentos.get(n)}
        encontrados = self._tools.call_tool(SITIOS, {"filtro": buscado, "limite": _MAX_BUSQUEDA, **niveles})
        sitios = encontrados.get("sitios") or []
        suyos = [s for s in sitios if pegado(s.get("nombre")).endswith(pegado(buscado))]
        if len(sitios) < self._min_registros or len(suyos) != 1:
            return argumentos, None
        return {**argumentos, "sitio": suyos[0]["id"]}, f"Se consultó «{suyos[0]['nombre']}»."

    def _lugares(self, buscado: str, argumentos: dict[str, Any]) -> tuple[list[dict], int] | None:
        """Los lugares con ese nombre y cuántos registros quedaron sin ubicar. None si no hay nada que resolver: son
        pocos, es una vereda o un municipio, o el servidor no los pudo agrupar."""
        pedidos = {n: str(argumentos[n]) for n in _NIVELES if argumentos.get(n)}
        gas = str(argumentos.get("gas") or argumentos.get("variable") or "")
        encontrado = self._tools.call_tool(AGRUPAR, {"nombre": buscado, "gas": gas, **pedidos})
        lugares = encontrado.get("lugares") or []
        if argumentos.get("latitud") is not None and argumentos.get("longitud") is not None:  # ya eligieron el punto
            lugares = _solo_el_punto(lugares, argumentos)
        if not lugares or encontrado["total_registros"] < self._min_registros:
            return None
        return lugares, encontrado["sin_coordenadas"]

    def _preguntar_cual(self, buscado: str, lugares: list[dict]) -> dict[str, Any]:
        opciones = _nombrar(buscado, lugares)[:self._max_opciones]
        faltan = (f" Son los {len(opciones)} con más registros: di que hay {len(lugares)} y que también puede decir el "
                  "municipio." if len(opciones) < len(lugares) else "")
        return {"opciones": opciones, "nota": (
            f"Ese nombre está en {len(lugares)} lugares distintos con mediciones. No los sumes ni elijas: pregunta "
            f"cuál, copiando estas opciones, con el punto si lo traen, y ofrece verlos todos.{faltan} Cuando elija, "
            f"llama {MEDICIONES} con el nombre de la opción en «sitio» y su municipio, o la latitud y la longitud del "
            "punto si la opción lo trae. Si los quiere todos, llámala con el nombre que dijo, sin municipio.")}


def _solo_el_punto(lugares: list[dict], cerca_de: dict[str, Any]) -> list[dict]:
    """El lugar, solo con su punto más cercano al que se pide; ninguno si no hay uno ahí."""
    metros, n, punto = min(((_a_metros(p, cerca_de), n, p) for n, lugar in enumerate(lugares)
                            for p in lugar["puntos"]), key=lambda x: x[0], default=(math.inf, 0, None))
    if metros > _CERCA_M:
        return []
    return [{**lugares[n], "puntos": [punto], "registros": len(punto["ids"]),
             "con_mediciones": punto["con_mediciones"]}]


def _con_mediciones(lugares: list[dict]) -> list[dict]:
    """Los que tienen mediciones; si el servidor no pudo saberlo (None), todos."""
    return [x for x in lugares if x["con_mediciones"] is None or x["con_mediciones"] > 0]


def _a_metros(uno: dict, otro: dict) -> float:
    lat1, lon1, lat2, lon2 = (math.radians(float(v)) for v in (uno["latitud"], uno["longitud"],
                                                              otro["latitud"], otro["longitud"]))
    return 6_371_000 * math.hypot(lat2 - lat1, (lon2 - lon1) * math.cos((lat1 + lat2) / 2))


def _distancia(metros: float) -> str:
    return f"{metros / 1000:.1f} km".replace(".", ",") if metros >= 1000 else f"{metros:.0f} m"


def _nombrar(buscado: str, lugares: list[dict]) -> list[str]:
    """Cada lugar con su nombre y dónde queda; si dos se describen igual, con su punto."""
    descritos = [_describir(x, buscado) for x in lugares]
    claves = [pegado(d) for d in descritos]  # «calostros» y «Calostros» se leen igual
    nombres = []
    for descrito, clave, lugar in zip(descritos, claves, lugares):
        if claves.count(clave) > 1:
            punto = lugar["puntos"][0]
            metros = _a_metros(lugares[0]["puntos"][0], punto)
            descrito += (f", punto {punto['latitud']:.5f}, {punto['longitud']:.5f}"
                         + (f" (a {_distancia(metros)} del primero)" if metros else ""))
        nombres.append(descrito)
    return nombres


def _describir(lugar: dict, buscado: str) -> str:
    """El nombre y dónde queda, con lo que traen los registros."""
    partes = [f"PNN {lugar['parque']}"] if lugar.get("parque") else []
    partes += [f"{nivel} {lugar[nivel]}" for nivel in ("vereda", "municipio") if lugar.get(nivel)]
    return f"«{lugar.get('nombre') or _en_una_linea(buscado)}»{' (' + ', '.join(partes) + ')' if partes else ''}"


def _tamano(lugar: dict) -> str:
    """«26 sitios registrados en el mismo punto» o «58 sitios registrados en 2 puntos, el más lejano a 3,2 km del primero»."""
    puntos = lugar["puntos"]
    if len(puntos) == 1:
        return f"{lugar['registros']} sitios registrados en el mismo punto"
    lejos = max(_a_metros(puntos[0], p) for p in puntos)
    return f"{lugar['registros']} sitios registrados en {len(puntos)} puntos, el más lejano a {_distancia(lejos)} del primero"


def _aviso(consultado: _Consultado, otros: int, hay_datos: bool, sin_coordenadas: int) -> str:
    if len(consultado.lugares) == 1:
        [lugar] = consultado.lugares
        partes = [f"{consultado.nombres[0]} tiene {_tamano(lugar)}: se consultó el lugar entero. {_UN_LUGAR} No "
                  "preguntes cuál. Cuenta lo que hay, sin nombrar los códigos de los "
                  "registros."]
        if len(lugar["puntos"]) > 1:
            partes.append("Di también en cuántos puntos hay mediciones («puntos_con_mediciones»).")
    else:
        partes = [f"Se consultaron los {len(consultado.lugares)} lugares con ese nombre. Son distintos: cuenta cada uno "
                  "aparte, con lo que dice «por_lugar», y no los sumes."]
    partes.append("Cada valor va con su fecha y su unidad; si dice «sin unidad», di que no está registrada.")
    if otros:
        partes.append(f"Hay {'otro lugar' if otros == 1 else f'otros {otros} lugares'} con ese nombre o uno parecido, sin "
                      "mediciones" + (": dilo en pocas palabras." if hay_datos else " tampoco: dilo."))
    if sin_coordenadas:
        partes.append(f"Aparte hay {sin_coordenadas} registro{'s' if sin_coordenadas > 1 else ''} con ese nombre sin "
                      "coordenadas, que no se incluyeron: dilo.")
    return " ".join([*partes, f"Termina con: «{CIERRE}»"])


def _por_lugares(resultado: dict[str, Any], consultado: _Consultado) -> dict[str, Any]:
    """El resultado contado por lugares: sin el registro del que salió cada valor."""
    de_quien = {i: nombre for lugar, nombre in zip(consultado.lugares, consultado.nombres)
                for punto in lugar["puntos"] for i in punto["ids"]}
    varios = len(consultado.lugares) > 1

    def sin_sitio(fila: dict) -> dict:
        limpia = {k: v for k, v in fila.items() if k not in ("sitio", "sitio_id")}
        return limpia | ({"lugar": de_quien.get(fila.get("sitio_id"))} if varios else {})

    salida = {k: v for k, v in resultado.items() if k != "sitios"}
    salida |= {"ambito": "; ".join(consultado.nombres), LUGAR_COMPLETO: True}
    if "sitios" in resultado:
        medidos = {s["id"] for s in resultado["sitios"]}
        salida["registros_con_mediciones"] = len(medidos)
        salida["puntos_con_mediciones"] = sum(bool(medidos & set(p["ids"])) for lugar in consultado.lugares
                                              for p in lugar["puntos"])
        if varios:
            salida["por_lugar"] = _sumar(resultado["sitios"], de_quien)
    if "mediciones" in resultado:
        salida["mediciones"] = [sin_sitio(m) for m in resultado["mediciones"]]
    if "mayor_por_unidad" in resultado:
        salida["mayor_por_unidad"] = {u: sin_sitio(m) for u, m in resultado["mayor_por_unidad"].items()}
    return salida


def _sumar(sitios: list[dict], de_quien: dict[int, str]) -> list[dict[str, Any]]:
    """Cuántas mediciones hay en cada lugar y su mayor valor en cada unidad."""
    lugares: dict[str, dict[str, Any]] = {}
    for sitio in sitios:
        suyo = lugares.setdefault(de_quien[sitio["id"]], {"mediciones": 0, "maximo_por_unidad": {}})
        suyo["mediciones"] += sitio["mediciones"]
        for unidad, valor in sitio["maximo_por_unidad"].items():
            suyo["maximo_por_unidad"][unidad] = max(valor, suyo["maximo_por_unidad"].get(unidad, valor))
    return [{"lugar": nombre, **datos} for nombre, datos in lugares.items()]
