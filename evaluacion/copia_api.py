"""Copia local de los GET de la API pública y referencias del banco a ella.

Los valores que dependen de los datos reales (marcadores de ``parametros`` y
``valores_esperados`` de las preguntas con ``dato: sí``) no se escriben en el banco: se
calculan, antes de la primera pregunta, sobre una copia de las respuestas GET de la API
pública guardada en un archivo local. Nada de esto escribe en el backend.

Formato del archivo (lo produce la captura de la API y lo lee el ejecutor)::

    {"formato": "colflux-copia-api/1", "fecha": "2026-12-10T15:00:00Z",
     "base_url": "https://…", "sha256": "<sha256 de las respuestas en forma canónica>",
     "respuestas": {"/api/geo/sitios/": {"estado": 200, "cuerpo": {...}}, ...}}

La clave de ``respuestas`` es la ruta con su consulta, tal cual se pidió. ``sha256`` se
calcula con ``sha256_respuestas`` y el ejecutor lo verifica (una copia editada a mano se
rechaza); además registra el sha256 del archivo.

Referencias en el banco (cadenas que empiezan por ``copia:``)::

    copia:<ruta>|<paso>|<paso>...

Cada paso es una operación o un camino. Operaciones: ``contar``, ``unicos``, ``primero``,
``ultimo``, ``min``, ``max``, ``promedio`` (media de los números de la lista), ``max_por:<campo>``,
``min_por:<campo>``, ``redondear:<n>`` e ``igual:<valor>`` (guarda: deja pasar el valor solo si
es exactamente ese; si no, la referencia no resuelve).
Un camino usa puntos y corchetes: ``features.properties.id`` (un nombre sobre una lista se
aplica a cada elemento), ``features[0]``, ``features[-1]``, ``features[properties.id=105]``
(filtra la lista por igualdad), ``features[properties.promedio!=None]`` (por desigualdad; ``=`` y
``!=`` comparan el texto exacto, con mayúsculas y tildes; «None» es un campo nulo o ausente y un
valor vacío, ``[campo=]``, es el texto vacío, que «None» no incluye) y
``features[properties.nombre~=laguna]`` (filtra por texto
contenido, comparado como lo hace el bot: sin tildes, mayúsculas, espacios ni signos; para nombres
que se repiten con prefijos y sufijos, como las series «…_lagunaseca_1», «…_lagunaseca_2»; un
texto vacío no resuelve). Ejemplos:

    copia:/api/geo/sitios/|features|contar                          → 113
    copia:/api/geo/sitios/|features.properties.departamento|unicos   → ["Caldas", ...]
    copia:/api/geo/sitios/|features[properties.id=105]|primero|properties.vereda
    copia:/api/geo/series/?gas=CH4&sitio=105|resultados|max_por:fecha|valor
    copia:/api/geo/series/|resultados[sitio_nombre~=lagunaseca]|contar
    copia:/api/geo/series/?gas=CO2&sitio=105|resultados[unidad=umol_m2_s].valor|promedio|redondear:4
    copia:/api/geo/resumen/?nivel=sitio|features[properties.departamento=Caldas][properties.promedio!=None]|contar|igual:0
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from evaluacion.esquema import motivo_error_so

FORMATO = "colflux-copia-api/1"
PREFIJO = "copia:"
PIEZA = "copia_api"


class ErrorCopia(ValueError):
    """La copia no se puede usar (ilegible, alterada o con otro formato)."""


class NoResoluble(ValueError):
    """La referencia no se puede calcular con esta copia."""


def canonico(respuestas: dict[str, Any]) -> bytes:
    return json.dumps(respuestas, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def sha256_respuestas(respuestas: dict[str, Any]) -> str:
    return hashlib.sha256(canonico(respuestas)).hexdigest()


@dataclass
class CopiaApi:
    ruta: str
    fecha: str
    base_url: str
    sha256: str
    sha256_archivo: str
    respuestas: dict[str, Any] = field(default_factory=dict)

    def registro(self) -> dict[str, Any]:
        """Lo que la corrida guarda de la copia (sin las respuestas)."""
        return {"ruta": self.ruta, "fecha": self.fecha, "base_url": self.base_url, "sha256": self.sha256,
                "sha256_archivo": self.sha256_archivo, "rutas": sorted(self.respuestas)}

    def cuerpo(self, ruta: str) -> Any:
        r = self.respuestas.get(ruta)
        if not isinstance(r, dict) or "cuerpo" not in r:
            raise NoResoluble(f"la copia no tiene la ruta {ruta}")
        if r.get("estado") != 200:
            raise NoResoluble(f"la ruta {ruta} respondió {r.get('estado')} en la copia")
        return r["cuerpo"]


def cargar_copia(ruta: str | Path) -> CopiaApi:
    ruta = Path(ruta)
    try:
        crudo = ruta.read_bytes()
    except OSError as exc:
        raise ErrorCopia(f"no se pudo leer la copia de la API {ruta}: {motivo_error_so(exc)}. Revisa la ruta "
                         "(la deja python -m evaluacion.capturar_api con --salida)") from exc
    try:
        datos = json.loads(crudo)
    except ValueError as exc:
        donde = (f" (línea {exc.lineno}, columna {exc.colno})" if isinstance(exc, json.JSONDecodeError)
                 else " (no es texto UTF-8)")
        raise ErrorCopia(f"la copia de la API {ruta} no es un JSON válido{donde}. Vuelve a capturarla con "
                         "python -m evaluacion.capturar_api") from exc
    if not isinstance(datos, dict) or datos.get("formato") != FORMATO:
        raise ErrorCopia(f"{ruta}: formato {datos.get('formato') if isinstance(datos, dict) else None!r}, "
                         f"se esperaba {FORMATO!r}")
    respuestas = datos.get("respuestas")
    if not isinstance(respuestas, dict):
        raise ErrorCopia(f"{ruta}: falta «respuestas»")
    calculado = sha256_respuestas(respuestas)
    if datos.get("sha256") != calculado:
        raise ErrorCopia(f"{ruta}: el sha256 no coincide con las respuestas (¿copia editada?)")
    return CopiaApi(ruta=str(ruta), fecha=str(datos.get("fecha") or ""), base_url=str(datos.get("base_url") or ""),
                    sha256=calculado, sha256_archivo=hashlib.sha256(crudo).hexdigest(), respuestas=respuestas)


def es_referencia(valor: Any) -> bool:
    return isinstance(valor, str) and valor.startswith(PREFIJO)


def ruta_de(referencia: str) -> str:
    return referencia[len(PREFIJO):].split("|", 1)[0].strip()


_TOKEN = re.compile(r"\[([^\]]*)\]|([^.\[\]]+)|(\.)")


def _campo(objeto: Any, camino: str) -> Any:
    for parte in camino.split("."):
        if not isinstance(objeto, dict) or parte not in objeto:
            return None
        objeto = objeto[parte]
    return objeto


def _normalizar_texto(texto: str) -> str:
    """Minúsculas, sin tildes (NFKD), solo letras y dígitos: la misma comparación que hace el bot
    con los nombres de sitio (``mcp_server.texto.normalizar``), sin importar ese paquete."""
    base = unicodedata.normalize("NFKD", texto.lower())
    return "".join(c for c in base if c.isalnum())


def _camino(valor: Any, camino: str) -> Any:
    pos = 0
    while pos < len(camino):
        m = _TOKEN.match(camino, pos)
        if not m:
            raise NoResoluble(f"camino inválido «{camino}»")
        pos = m.end()
        corchete, nombre = m.group(1), m.group(2)
        if m.group(3):
            continue
        if nombre is not None:
            if isinstance(valor, list):
                valor = [v[nombre] for v in valor if isinstance(v, dict) and nombre in v]
            elif isinstance(valor, dict) and nombre in valor:
                valor = valor[nombre]
            else:
                raise NoResoluble(f"no existe «{nombre}»")
        elif corchete == "*":
            if not isinstance(valor, list):
                raise NoResoluble("[*] sobre algo que no es una lista")
        elif re.fullmatch(r"-?\d+", corchete or ""):
            if not isinstance(valor, list):
                raise NoResoluble(f"[{corchete}] sobre algo que no es una lista")
            try:
                valor = valor[int(corchete)]
            except IndexError as exc:
                raise NoResoluble(f"índice {corchete} fuera de la lista") from exc
        elif corchete and "=" in corchete:
            campo, buscado = (x.strip() for x in corchete.split("=", 1))
            if not isinstance(valor, list):
                raise NoResoluble(f"filtro [{corchete}] sobre algo que no es una lista")
            if campo.endswith("~"):
                # Texto contenido, normalizado como lo compara el bot (mcp_server/texto.py: NFKD, sin
                # tildes, mayúsculas, espacios ni signos). Un texto buscado que queda vacío es un error
                # del banco (coincidiría con todo); un campo vacío, ausente o no textual no coincide.
                campo, buscado = campo[:-1].strip(), _normalizar_texto(buscado)
                if not buscado:
                    raise NoResoluble(f"filtro [{corchete}] sin texto que buscar")
                valor = [v for v in valor if isinstance(_campo(v, campo), str)
                         and buscado in _normalizar_texto(_campo(v, campo))]
            elif campo.endswith("!"):
                # Distinto de: [properties.promedio!=None] deja los que tienen valor.
                campo = campo[:-1].strip()
                valor = [v for v in valor if str(_campo(v, campo)) != buscado]
            else:
                valor = [v for v in valor if str(_campo(v, campo)) == buscado]
        else:
            raise NoResoluble(f"corchete inválido [{corchete}]")
    return valor


def _lista(valor: Any, op: str) -> list:
    if not isinstance(valor, list):
        raise NoResoluble(f"«{op}» necesita una lista")
    return valor


def _igual(valor: Any, esperado: str) -> bool:
    if isinstance(valor, (int, float)) and not isinstance(valor, bool):
        try:
            return float(esperado) == float(valor)
        except ValueError:
            return False
    return str(valor) == esperado


def _paso(valor: Any, paso: str) -> Any:
    op, _, arg = paso.partition(":")
    if op == "contar":
        return len(_lista(valor, op))
    if op == "unicos":
        return sorted({str(v).strip() for v in _lista(valor, op) if v not in (None, "") and str(v).strip()})
    if op in ("primero", "ultimo"):
        lista = _lista(valor, op)
        if not lista:
            raise NoResoluble(f"«{op}» sobre una lista vacía")
        return lista[0] if op == "primero" else lista[-1]
    if op in ("min", "max"):
        numeros = [v for v in _lista(valor, op) if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if not numeros:
            raise NoResoluble(f"«{op}» sin números")
        return min(numeros) if op == "min" else max(numeros)
    if op == "promedio" and not arg:
        numeros = [v for v in _lista(valor, op) if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if not numeros:
            raise NoResoluble("«promedio» sin números")
        return sum(numeros) / len(numeros)
    if op in ("max_por", "min_por") and arg:
        candidatos = [v for v in _lista(valor, op) if _campo(v, arg) is not None]
        if not candidatos:
            raise NoResoluble(f"«{op}:{arg}» sin elementos con ese campo")
        elegir = max if op == "max_por" else min
        return elegir(candidatos, key=lambda v: _campo(v, arg))
    if op == "igual":
        # Guarda: el valor debe ser exactamente ese (p. ej. «contar|igual:0» para «X no tiene
        # mediciones»); si la API cambia, la referencia deja de resolver y el banco lo reporta.
        # Un número se compara como número (1 = 1.0); lo demás, como texto exacto.
        esperado = arg.strip()
        if not esperado:
            raise NoResoluble("«igual:» sin valor que comparar")
        if not _igual(valor, esperado):
            raise NoResoluble(f"se esperaba {esperado} y la copia da {valor}")
        return valor
    if op == "redondear" and re.fullmatch(r"\d+", arg):
        if not isinstance(valor, (int, float)) or isinstance(valor, bool):
            raise NoResoluble("«redondear» necesita un número")
        return round(valor, int(arg))
    return _camino(valor, paso)


def resolver(referencia: str, copia: CopiaApi | None, *, permitir_vacia: bool = False) -> Any:
    """Valor de una referencia ``copia:…``; ``NoResoluble`` si no se puede calcular.

    ``permitir_vacia``: una lista vacía al final es un dato válido (la API real no tiene
    elementos: la respuesta esperada es negativa) y se devuelve ``[]``. Sin ella, o si el valor
    es None o «», no hay valor que usar."""
    if copia is None:
        raise NoResoluble("no hay copia de la API (usa --copia-api)")
    pasos = [p.strip() for p in referencia[len(PREFIJO):].split("|")]
    valor = copia.cuerpo(pasos[0])
    for paso in pasos[1:]:
        if paso:
            valor = _paso(valor, paso)
    if valor == [] and permitir_vacia:
        return []
    if valor is None or valor == [] or valor == "":
        raise NoResoluble(f"«{referencia}» no da ningún valor")
    return valor


def _escalar(valor: Any) -> bool:
    return isinstance(valor, (str, int, float)) and not isinstance(valor, bool)


@dataclass
class Relleno:
    parametros: dict[str, Any] = field(default_factory=dict)
    valores_esperados: list[Any] = field(default_factory=list)
    referencias: dict[str, Any] = field(default_factory=dict)  # referencia → valor calculado
    falta: str | None = None  # motivo si no se pudo llenar
    # La falta es un error del banco (una referencia que no resuelve con la copia), no una pieza
    # ausente del entorno: se reporta en ``errores_banco``, no como falta de insumo.
    error_banco: bool = False
    # Referencias de valores_esperados que dieron una lista vacía (dato real: no hay elementos).
    vacias: list[str] = field(default_factory=list)


def rellenar(parametros: dict[str, Any], valores: list[Any], dato: bool | None, copia: CopiaApi | None) -> Relleno:
    """Calcula los marcadores y los valores esperados de una pregunta desde la copia.

    - Pregunta con ``dato`` y sin copia: ``falta`` (pieza ausente del entorno; no es del banco).
    - Referencia que no resuelve (ruta ausente o con error en la copia, camino u operación que
      no aplica a los datos, marcador que no da un valor simple): ``falta`` con
      ``error_banco=True``.
    - Valor esperado que da una lista vacía: es un dato válido (la API real no tiene elementos y
      la respuesta correcta es negativa); no añade valores y queda en ``vacias``. Un marcador
      vacío, en cambio, no se puede poner en el texto: error del banco."""
    r = Relleno()
    if dato and copia is None:
        r.falta = "la pregunta depende de un dato real y no hay copia de la API"
        return r
    if copia is None and any(es_referencia(v) for v in [*parametros.values(), *valores]):
        r.falta = "la pregunta usa valores de la copia de la API y no hay copia (usa --copia-api)"
        return r
    try:
        for nombre, valor in parametros.items():
            if es_referencia(valor):
                calculado = resolver(valor, copia)
                if not _escalar(calculado):
                    raise NoResoluble(f"el marcador {{{nombre}}} no da un valor simple")
                r.referencias[valor] = calculado
                valor = calculado
            r.parametros[nombre] = valor
        for valor in valores:
            if es_referencia(valor):
                calculado = resolver(valor, copia, permitir_vacia=True)
                r.referencias[valor] = calculado
                if calculado == []:
                    r.vacias.append(valor)
                lista = calculado if isinstance(calculado, list) else [calculado]
                if not all(_escalar(v) for v in lista):
                    raise NoResoluble(f"«{valor}» no da valores simples")
                r.valores_esperados.extend(lista)
            else:
                r.valores_esperados.append(valor)
    except NoResoluble as exc:
        r.falta = str(exc)
        r.error_banco = True
    return r


def rutas_requeridas(preguntas) -> list[str]:
    """Rutas de la API que el banco necesita en la copia (para la captura)."""
    rutas: set[str] = set()
    for p in preguntas:
        for valor in [*p.parametros.values(), *p.valores_esperados]:
            if es_referencia(valor):
                rutas.add(ruta_de(valor))
    return sorted(rutas)
