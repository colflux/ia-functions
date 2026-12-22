"""Corrige por código lo que las herramientas dicen de los lugares, antes de que lo lea el modelo.

- Varios registros con el nombre buscado: cuántos son, en qué municipios y cuántos no lo tienen.
- El grupo «sin dato»: sale de la lista de departamentos, municipios o veredas a un campo aparte.
- Un proyecto buscado como sitio: qué consulta usar con ese proyecto.

No inventa ubicaciones: solo cuenta lo que trae el resultado. Va antes de resultados_compactos para
contar sobre todo lo que devolvió la herramienta y no sobre la muestra."""
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from typing import Any

from app.domain.services.piezas.turno import Ajuste

_SIN_DATO = "sin dato"
_SIN_REGISTRADO = {"departamento": "sin_departamento_registrado", "municipio": "sin_municipio_registrado",
                   "vereda": "sin_vereda_registrada"}
# Los argumentos con los que las herramientas buscan un sitio o un lugar.
_ARGUMENTOS_DE_LUGAR = ("sitio", "filtro", "vereda", "municipio", "departamento")
# Cómo empiezan los errores de las herramientas cuando el sitio o el lugar no existe. «Coincide con
# varios» o «demasiados» no están: ahí sí hubo resultados.
_NO_EXISTE = re.compile(r"(Ningún sitio coincide|No hay ningún sitio|No encontré (vereda|municipio|departamento) )")
_PALABRAS_DE_RELLENO = {"proyecto", "sitio", "sitios", "el", "la", "de", "del"}
# El nombre que el servidor de sitios le pone al que no tiene: su paréntesis repite el lugar.
_NOMBRE_GENERADO = re.compile(r"(Sitio \d+) \(.*\)")


class AvisosDeLugar(Ajuste):
    def __init__(self, proyectos: Iterable[str]) -> None:
        self._proyectos = {_palabras(p): p for p in proyectos}

    def ajustar(self, herramienta: str, resultado: dict[str, Any],
                argumentos: dict[str, Any] | None = None) -> dict[str, Any]:
        argumentos = argumentos or {}
        resultado = _sin_el_grupo_sin_dato(herramienta, resultado)
        if herramienta == "listar_sitios":
            resultado = _registros_con_ese_nombre(resultado, str(argumentos.get("filtro") or "").strip())
        return self._proyecto_como_sitio(herramienta, resultado, argumentos)

    def _proyecto_como_sitio(self, herramienta: str, resultado: dict[str, Any],
                             argumentos: dict[str, Any]) -> dict[str, Any]:
        if not _no_encontro(resultado):
            return resultado
        for clave in _ARGUMENTOS_DE_LUGAR:
            buscado = tuple(p for p in _palabras(argumentos.get(clave)) if p not in _PALABRAS_DE_RELLENO)
            if proyecto := self._proyectos.get(buscado):
                return {**resultado, "aviso_proyecto": _consulta_del_proyecto(proyecto, herramienta, argumentos)}
        return resultado


def _sin_el_grupo_sin_dato(herramienta: str, resultado: dict[str, Any]) -> dict[str, Any]:
    if herramienta == "listar_sitios":
        clave, nivel, cuenta = "elige_uno_de", resultado.get("nivel"), "sitios"
    elif herramienta == "consultar_promedio":
        clave, nivel, cuenta = "grupos", resultado.get("agrupado_por"), "mediciones"
    else:
        return resultado
    grupos = resultado.get(clave) or []
    sin_dato = [g for g in grupos if _vacio(g.get("nombre"))]
    if nivel not in _SIN_REGISTRADO or not sin_dato:
        return resultado
    corto = {**resultado, clave: [g for g in grupos if not _vacio(g.get("nombre"))]}
    aparte = {c: v for g in sin_dato for c, v in g.items() if c != "nombre"}
    aparte["nota"] = (f"Son {cuenta} sin {nivel} registrado: no son un {nivel}, no los pongas en esa lista. "
                      "Los totales los incluyen.")
    corto[_SIN_REGISTRADO[nivel]] = aparte
    return corto


def _registros_con_ese_nombre(resultado: dict[str, Any], buscado: str) -> dict[str, Any]:
    nombre = _pegado(buscado)
    if len(nombre) < 3 or nombre.isdigit():
        return resultado
    sitios = resultado.get("sitios") or []
    iguales = [s for s in sitios if nombre in _pegado(_nombre_propio(s.get("nombre")))]
    if len(iguales) < 2:
        return resultado
    lugares = Counter((s.get("municipio"), s.get("departamento")) for s in iguales if not _vacio(s.get("municipio")))
    sin_municipio = len(iguales) - sum(lugares.values())
    total = resultado.get("total_sitios", len(sitios))
    parcial = total > len(sitios)
    if parcial:
        cuantos = (f"La búsqueda de «{buscado}» encontró {total} registros, pero esta consulta solo entregó "
                   f"{len(sitios)}: los municipios y los que no lo tienen se contaron sobre los {len(iguales)} "
                   f"entregados que llevan ese nombre, no sobre los {total}. Dilo así.")
    else:
        cuantos = f"Hay {len(iguales)} registros con «{buscado}» en el nombre."
    return {**resultado, "registros_con_ese_nombre": {
        "total": total if parcial else len(iguales),
        "contados": len(iguales),
        "municipios": [{"municipio": m, "departamento": d, "registros": n} for (m, d), n in lugares.most_common()],
        "sin_municipio": sin_municipio,
        "nota": (f"{cuantos} En la respuesta di cuántos registros son, en qué municipios están y cuántos no tienen "
                 "municipio registrado. Pueden ser series de medición del mismo lugar: no los llames duplicados. No "
                 "les supongas una ubicación a los que no la tienen."),
    }}


def _consulta_del_proyecto(proyecto: str, herramienta: str, argumentos: dict[str, Any]) -> str:
    tipo = str(argumentos.get("tipo") or "").strip().lower() if herramienta == "consultar_datos_campo" else ""
    if tipo in ("clima", "mom"):
        que = f"tipo='{tipo}'"
    else:
        que = ("tipo='clima' (temperatura del suelo y del aire, presión, humedad, punto de rocío y nivel de agua) "
               "o tipo='mom' (materia orgánica muerta)")
    fecha = str(argumentos.get("fecha") or "").strip()
    desde, hasta = (str(argumentos.get(c) or "")[:4] for c in ("desde", "hasta"))
    if not fecha and desde and desde == hasta:
        fecha = desde
    con_fecha = f" y fecha='{fecha}'" if fecha else ""
    return (f"«{proyecto}» es un proyecto, no un sitio ni un lugar. Para sus datos de campo llama "
            f"consultar_datos_campo con proyecto='{proyecto}', {que}{con_fecha}, sin el parámetro sitio. Las "
            "consultas de gases no filtran por proyecto.")


def _no_encontro(resultado: dict[str, Any]) -> bool:
    return bool(resultado.get("sin_resultados")
                or (resultado.get("sin_datos") and "lugar" in resultado)
                or _NO_EXISTE.match(str(resultado.get("error") or "")))


def _vacio(valor: Any) -> bool:
    return str(valor or "").strip().lower() in ("", _SIN_DATO)


def _nombre_propio(nombre: Any) -> str:
    generado = _NOMBRE_GENERADO.fullmatch(str(nombre or ""))
    return generado.group(1) if generado else str(nombre or "")


def _palabras(texto: Any) -> tuple[str, ...]:
    """En minúsculas y sin tildes."""
    base = unicodedata.normalize("NFKD", str(texto or "").lower())
    return tuple(re.findall(r"[a-z0-9]+", "".join(c for c in base if not unicodedata.combining(c))))


def _pegado(texto: Any) -> str:
    """Como compara nombres el servidor de sitios: «san antonio» encuentra «SanAntonio»."""
    return "".join(_palabras(texto))
