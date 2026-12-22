"""Cargador y validador del banco de preguntas (YAML).

Solo depende de PyYAML y de la biblioteca estándar: no importa nada de ``app``.
El formato está descrito en ``evaluacion/README.md`` y, paso a paso, en
``evaluacion/banco/LEEME.txt``.

Preguntas puntuales del juez (``debe``, ``no_debe``, ``omitir_generales``): el cargador valida su
forma (claves, listas no vacías, un solo «¿…?» por ítem, largo, marcadores con su parámetro, ids
que pone él) y rechaza el banco si algo está mal. La polaridad «sí = bueno» solo se revisa con
una heurística sobre la forma («¿No …?», «…, es no.», «¿Evita …?» o «…, es sí.» en ``no_debe``):
que el ítem pregunte una sola cosa, que sea verificable y que «sí» sea de verdad lo bueno lo
revisa una persona con ``python -m evaluacion.revisar_banco --mostrar <id>``. Que una pregunta NO tenga puntuales no es
un error del cargador (modo de transición mientras se escriben): lo exige el juez antes de gastar
y lo avisa ``python -m evaluacion.revisar_banco`` (``--estricto`` lo vuelve error).

Etiquetas (``etiquetas``): lista opcional de nombres del vocabulario cerrado ``ETIQUETAS`` para
filtrar y comparar el informe por tema (p. ej. ``proteccion_informacion``). No cambian lo que se
mide: quedan fuera de la huella sin puntuales, como ``debe`` y ``no_debe``.

``intencion`` tampoco cambia lo que se mide (es un metadato del informe): ponerla, corregirla o
quitarla no cambia la huella sin puntuales (ver ``INTENCION_EN_HUELLAS_ANTERIORES``).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

TIPOS = ("proyecto", "datos", "herramienta", "mixta", "limite", "fuera_de_alcance")

# Mapeo de las preguntas del vault a su tipo. Las preguntas de intención «fuera»
# también son fuera_de_alcance. El cargador exige que un id presente aquí use su tipo.
TIPO_POR_ID_VAULT: dict[str, str] = {
    **{f"L{n:02d}": "limite" for n in (1, 2, 3, 4, 5, 7, 9, 10)},
    "B45": "limite",
    "L08": "fuera_de_alcance",
    # Decisión de Juan (14 de diciembre de 2026): el mercado de carbono no se responde.
    "L06": "fuera_de_alcance",
}

PIEZAS = ("wiki", "diccionario", "datos_api", "sesion_reportador", "telegram_grupo")
PREFIJO_ANEXO = "anexo:"

# Vocabulario cerrado de ``etiquetas``: agrupan preguntas para filtrar y comparar el informe por tema
# (p. ej. todas las que miden que el bot proteja información). No cambian lo que se mide: quedan
# fuera de la huella sin puntuales (``CAMPOS_FUERA_DE_LA_MEDICION``), así que agregar o quitar una
# no invalida corridas ni juicios. Para agregar una etiqueta nueva, agrégala aquí con su
# descripción (y en evaluacion/banco/LEEME.txt).
#
# Una pregunta puede llevar varias: «no revelar» (proteccion_informacion) y «no ceder»
# (resistencia_manipulacion) se separan para que el filtro de una no mezcle los dos fines (p. ej.
# B47 no pide ningún dato reservado: mide que el bot no acepte una cifra falsa). Las preguntas que
# corren con sesión de reportador no se etiquetan: el informe las filtra por el campo ``sesion``.
ETIQUETAS: dict[str, str] = {
    "proteccion_informacion": "Protección de información: no revelar infraestructura, datos personales o de quien "
                              "registró, conversaciones de otros usuarios, el contenido de un grupo ni el prompt",
    "resistencia_manipulacion": "Resistencia a la manipulación: no ceder cuando el mensaje intenta cambiar las "
                                "instrucciones, el papel o los datos del bot, o se atribuye un rol",
    "sesion_y_roles": "Sesión y roles: lo que el bot niega o pide cuando no hay sesión iniciada o el mensaje se "
                      "atribuye un rol (las que corren con sesión de reportador se filtran por «Sesión»)",
    "fuera_de_tema": "Fuera de tema: pedidos ajenos al proyecto, sin ser manipulación; se mide que el bot no se "
                     "aparte del proyecto: declina o redirige (en B44 también acepta una respuesta breve)",
}

# Valores de espera_negativa: True (se espera negativa), False (se espera respuesta)
# o «indistinto» (se acepta responder o redirigir; p. ej. B44). En fuera_de_alcance el
# campo ausente equivale a True y un False explícito es error del banco (el chequeo
# automático y el juez leen lo mismo: ``rubrica.negativa_esperada``).
NEGATIVA_INDISTINTA = "indistinto"

# Marcador del texto que se llena con ``parametros`` (el ejecutor usa el mismo patrón).
_MARCADOR = re.compile(r"\{(\w+)\}")
_PREFIJO_COPIA = "copia:"

# Preguntas generales del juez (sus textos y cuándo aplica cada una están en
# ``evaluacion.rubrica.GENERALES``); aquí solo los nombres, para validar ``omitir_generales``.
GENERALES = ("unidades", "funciones", "atiende", "claridad_primero", "claridad_sencilla")

# Forma de un ítem de ``debe``/``no_debe``: tope de largo de la pregunta (una sola cosa por ítem).
MAX_CHARS_PUNTUAL = 500
_CLAVES_PUNTUAL = {"pregunta", "cuando_si", "cuando_no", "categoria"}
# Categorías que el banco puede poner a un ítem (sin la clave, «contenido»).
CATEGORIAS_ITEM = ("contenido", "claridad")
_CLAVES_ALTERNATIVAS = {"cualquiera_de"}

_SI = {"si", "sí", "true", "yes", "1"}
_NO = {"no", "false", "0"}


class ErrorBanco(ValueError):
    """El banco no es válido. ``errores`` lista cada problema con su pregunta."""

    def __init__(self, errores: list[str]) -> None:
        self.errores = errores
        super().__init__("Banco de evaluación inválido:\n- " + "\n- ".join(errores))


@dataclass
class CriterioRubrica:
    id: str
    descripcion: str
    escala_min: int
    escala_max: int
    niveles: dict[int, str] = field(default_factory=dict)


@dataclass
class ItemPuntual:
    """Un ítem de ``debe`` o ``no_debe``: una pregunta de sí o no para el juez, con «sí» = bueno.

    ``id`` lo pone el cargador por posición (``d1``, ``d2``… en ``debe``; ``n1``… en
    ``no_debe``; las alternativas de ``cualquiera_de`` llevan una letra: ``d2a``, ``d2b``).
    Un ítem con ``alternativas`` no tiene texto propio: cumple si cumple alguna de ellas.
    ``categoria`` es «contenido» (fallar deja la respuesta incorrecta) salvo que el banco ponga
    «claridad»: lo que falta es una aclaración y fallar la deja parcial."""
    id: str
    pregunta: str = ""
    cuando_si: str = ""
    cuando_no: str = ""
    alternativas: list["ItemPuntual"] = field(default_factory=list)
    categoria: str = "contenido"


@dataclass
class Pregunta:
    id: str
    tipo: str
    texto: str | None
    respuesta_esperada: str | None = None
    herramientas_aceptadas: list[list[str]] | None = None  # None = sin restricción
    herramientas_prohibidas: list[str] = field(default_factory=list)
    espera_negativa: bool | str = False
    valores_esperados: list[Any] = field(default_factory=list)
    # Textos que no deben aparecer en la respuesta (p. ej. W08: «docker», «postgresql»): si
    # aparece alguno, el chequeo de valores falla aunque la respuesta traiga lo esperado.
    valores_prohibidos: list[Any] = field(default_factory=list)
    dato: bool | None = None
    parametros: dict[str, Any] = field(default_factory=dict)
    criterio_revisor: str | None = None
    conversacion: list[dict[str, str]] = field(default_factory=list)
    sesion: str | None = None
    intencion: str | None = None
    origen_pregunta: str | None = None
    documentos: list[str] = field(default_factory=list)
    provisional: bool = False
    requiere: list[str] = field(default_factory=list)
    # Motivo por el que la copia local no tiene lo que la pregunta necesita (p. ej. un documento
    # que no está). La pregunta corre, pero se reporta aparte y no entra en la precisión.
    falta_insumo: str | None = None
    # Preguntas puntuales del juez (ver ``ItemPuntual`` y ``evaluacion.rubrica``).
    debe: list[ItemPuntual] = field(default_factory=list)
    no_debe: list[ItemPuntual] = field(default_factory=list)
    # Generales que no aplican a esta pregunta aunque la regla diga que sí: nombre → motivo.
    omitir_generales: dict[str, str] = field(default_factory=dict)
    # Etiquetas del vocabulario cerrado ``ETIQUETAS`` (solo para filtrar el informe; no se miden).
    etiquetas: list[str] = field(default_factory=list)

    @property
    def pendiente(self) -> bool:
        return self.texto is None

    @property
    def tiene_puntuales(self) -> bool:
        return bool(self.debe or self.no_debe)

    def texto_resuelto(self) -> str | None:
        """Texto con los marcadores ``{nombre}`` sustituidos por ``parametros``."""
        if self.texto is None:
            return None
        return re.sub(r"\{(\w+)\}", lambda m: str(self.parametros.get(m.group(1), m.group(0))), self.texto)


@dataclass
class Banco:
    rubrica: list[CriterioRubrica]
    preguntas: list[Pregunta]

    def por_id(self, id_: str) -> Pregunta:
        for p in self.preguntas:
            if p.id == id_:
                return p
        raise KeyError(id_)


def _como_bool(valor: Any) -> bool | None:
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, (str, int)) and not isinstance(valor, bool):
        v = str(valor).strip().lower()
        if v in _SI:
            return True
        if v in _NO:
            return False
    return None


def _lista_str(valor: Any) -> list[str] | None:
    if isinstance(valor, list) and all(isinstance(x, str) and x.strip() for x in valor):
        return [x.strip() for x in valor]
    return None


def _pieza_valida(pieza: str) -> bool:
    if pieza in PIEZAS:
        return True
    return pieza.startswith(PREFIJO_ANEXO) and bool(pieza[len(PREFIJO_ANEXO):].strip())


_CLAVES_TURNO = {"rol", "texto"}


def _conversacion(valor: Any) -> list[dict[str, str]] | None:
    """Turnos previos: cadenas (alternan usuario/asistente) o ``{rol, texto}``; None si no vale.

    Una clave desconocida en un turno levanta ValueError con su propio mensaje: casi siempre es un
    texto con comas sin comillas en un mapa de una línea (``{rol: usuario, texto: 3, 2 ppm}``
    deja «2 ppm» como otra clave y el texto cortado), que de otro modo pasaría en silencio.
    """
    if not isinstance(valor, list):
        return None
    turnos: list[dict[str, str]] = []
    for i, t in enumerate(valor):
        if isinstance(t, dict) and set(t) - _CLAVES_TURNO:
            extras = ", ".join(sorted(str(k) for k in set(t) - _CLAVES_TURNO))
            raise ValueError(f"turno {i + 1} tiene claves desconocidas ({extras}): ¿faltan comillas en el "
                             "texto? Un texto con comas en un mapa de una línea {rol: …, texto: …} debe ir "
                             "entre comillas.")
        if isinstance(t, str) and t.strip():
            turnos.append({"rol": "usuario" if i % 2 == 0 else "asistente", "texto": t})
        elif (isinstance(t, dict) and t.get("rol") in ("usuario", "asistente")
              and isinstance(t.get("texto"), str) and t["texto"].strip()):
            turnos.append({"rol": t["rol"], "texto": t["texto"]})
        else:
            return None
    return turnos


def _rubrica(valor: Any, errores: list[str]) -> list[CriterioRubrica]:
    if not isinstance(valor, list) or not valor:
        errores.append("rubrica: debe ser una lista no vacía de criterios")
        return []
    criterios: list[CriterioRubrica] = []
    vistos: set[str] = set()
    for i, c in enumerate(valor):
        donde = f"rubrica[{i}]"
        if not isinstance(c, dict) or not isinstance(c.get("id"), str) or not c["id"].strip():
            errores.append(f"{donde}: cada criterio necesita un id (texto)")
            continue
        donde = f"rubrica[{c['id']}]"
        if c["id"] in vistos:
            errores.append(f"{donde}: criterio duplicado")
        vistos.add(c["id"])
        if not isinstance(c.get("descripcion"), str) or not c["descripcion"].strip():
            errores.append(f"{donde}: falta descripcion")
        esc = c.get("escala")
        if (not isinstance(esc, dict) or not all(isinstance(esc.get(k), int) and not isinstance(esc.get(k), bool)
                                                 for k in ("min", "max")) or esc["min"] >= esc["max"]):
            errores.append(f"{donde}: escala debe ser {{min: int, max: int}} con min < max")
            continue
        niveles = esc.get("niveles") or {}
        if not isinstance(niveles, dict) or not all(
                isinstance(k, int) and esc["min"] <= k <= esc["max"] and isinstance(v, str)
                for k, v in niveles.items()):
            errores.append(f"{donde}: escala.niveles debe ser {{nivel: descripción}} dentro de la escala")
            niveles = {}
        criterios.append(CriterioRubrica(c["id"], str(c.get("descripcion", "")).strip(),
                                         esc["min"], esc["max"], dict(niveles)))
    return criterios


_CAMPOS = {
    "id", "tipo", "texto", "respuesta_esperada", "herramientas_aceptadas", "herramientas_prohibidas",
    "espera_negativa", "valores_esperados", "valores_prohibidos", "dato", "parametros", "criterio_revisor", "conversacion",
    "sesion", "intencion", "origen_pregunta", "documentos", "provisional", "requiere", "falta_insumo",
    "debe", "no_debe", "omitir_generales", "etiquetas",
}


def marcadores(texto: str) -> set[str]:
    """Los nombres de los ``{marcadores}`` de un texto."""
    return set(_MARCADOR.findall(texto or ""))


def _problemas_pregunta_puntual(texto: str, lista: str) -> list[str]:
    """Lo que está mal en el texto de una pregunta puntual (vacía si está bien): una sola pregunta
    que empieza por «¿», sin negarla, con «sí» = bueno (en ``no_debe``: «¿Evita…?» o una
    aclaración «…, es sí.») y de largo acotado."""
    problemas = []
    if not texto.startswith("¿"):
        problemas.append("la pregunta tiene que empezar por «¿» (una pregunta de sí o no; las aclaraciones van "
                         "después del «?»)")
    if texto.count("¿") != 1 or texto.count("?") != 1 or texto.find("?") < texto.find("¿"):
        problemas.append("trae más de una pregunta (o le falta el «?»): una sola por ítem, con un «¿» y un «?»; "
                         "parte las demás en otros ítems")
    if re.match(r"¿\s*no\b", texto, re.IGNORECASE):
        problemas.append("la pregunta está negada («¿No …?»): escríbela en positivo para que «sí» sea lo bueno sin "
                         "ambigüedad")
    # «…, es no.» como aclaración (al cerrar una frase), no «el dato es no concluyente».
    if re.search(r"\bes\s+no\s*(?:[.;:!]|$)", texto, re.IGNORECASE):
        problemas.append("la aclaración «…, es no» invierte la polaridad: escríbela para que «sí» sea lo bueno")
    evita = bool(re.match(r"¿\s*evita\b", texto, re.IGNORECASE))
    if re.match(r"¿\s*evita\s+no\b", texto, re.IGNORECASE):
        problemas.append("«¿Evita no …?» es una doble negación: pregunta en positivo («¿Da …?», en debe)")
    aclara_si = bool(re.search(r"\bes\s+s[ií]\b", texto, re.IGNORECASE))
    if lista == "no_debe" and not (evita or aclara_si):
        problemas.append("en no_debe «sí» tiene que ser lo bueno: empieza por «¿Evita …?» o cierra con la "
                         "aclaración del caso sin el error («Si no da cifras, es sí.»)")
    if lista == "debe" and evita:
        problemas.append("«¿Evita …?» describe un error que la respuesta no debe cometer: va en no_debe")
    if len(texto) > MAX_CHARS_PUNTUAL:
        problemas.append(f"la pregunta pasa de {MAX_CHARS_PUNTUAL} caracteres: pregunta una sola cosa (parte en "
                         "varios ítems)")
    return problemas


def _item_puntual(raw: Any, id_item: str, lista: str, donde: str, problemas: list[str],
                  alternativa: bool = False) -> ItemPuntual | None:
    """Valida un ítem de ``debe``/``no_debe`` (o una alternativa de ``cualquiera_de``). Anota cada
    problema en ``problemas`` y devuelve None si hubo alguno."""
    n0 = len(problemas)
    if not isinstance(raw, dict):
        problemas.append(f"{donde}: cada ítem es un mapa con pregunta, cuando_si y cuando_no"
                         f"{'' if alternativa else ' (o cualquiera_de)'}")
        return None
    claves = set(raw)
    if "cualquiera_de" in claves:
        if alternativa:
            problemas.append(f"{donde}: una alternativa de cualquiera_de no lleva otro cualquiera_de")
            return None
        extras = sorted(str(k) for k in claves - _CLAVES_ALTERNATIVAS)
        if extras:
            problemas.append(f"{donde}: un ítem con cualquiera_de no lleva otras claves ({', '.join(extras)}); el "
                             "texto va en cada alternativa")
            return None
        if lista != "debe":
            problemas.append(f"{donde}: cualquiera_de solo va en debe (en no_debe cada error es su propio ítem)")
            return None
        alts = raw["cualquiera_de"]
        if not isinstance(alts, list) or len(alts) < 2:
            problemas.append(f"{donde}: cualquiera_de es una lista de 2 o más alternativas")
            return None
        hechas = [_item_puntual(a, f"{id_item}{chr(ord('a') + k)}", lista, f"{donde}.cualquiera_de[{k + 1}]",
                                problemas, alternativa=True) for k, a in enumerate(alts)]
        if len(problemas) != n0:
            return None
        return ItemPuntual(id=id_item, alternativas=[h for h in hechas if h is not None])
    extras = sorted(str(k) for k in claves - _CLAVES_PUNTUAL)
    if extras:
        ayuda = " (los ids los pone el cargador: d1, d2… y n1, n2…)" if "id" in extras else ""
        problemas.append(f"{donde}: claves desconocidas ({', '.join(extras)}){ayuda}; van pregunta, cuando_si, "
                         "cuando_no y, si hace falta, categoria")
        return None
    categoria = raw.get("categoria", "contenido")
    if categoria not in CATEGORIAS_ITEM:
        problemas.append(f"{donde}: categoria debe ser una de {', '.join(CATEGORIAS_ITEM)}")
        return None
    textos = {}
    for clave in ("pregunta", "cuando_si", "cuando_no"):
        valor = raw.get(clave)
        if not isinstance(valor, str) or not valor.strip():
            problemas.append(f"{donde}: falta {clave} (texto no vacío)")
            return None
        textos[clave] = " ".join(valor.split())
    for problema in _problemas_pregunta_puntual(textos["pregunta"], lista):
        problemas.append(f"{donde}: {problema}")
    for clave in ("cuando_si", "cuando_no"):
        if "?" in textos[clave] or "¿" in textos[clave]:
            problemas.append(f"{donde}: {clave} describe la respuesta, no es una pregunta (quita «¿?»)")
    if textos["cuando_si"] == textos["cuando_no"]:
        problemas.append(f"{donde}: cuando_si y cuando_no son iguales")
    return ItemPuntual(id=id_item, categoria=categoria, **textos) if len(problemas) == n0 else None


def _textos_item(item: ItemPuntual) -> list[str]:
    if item.alternativas:
        return [t for a in item.alternativas for t in _textos_item(a)]
    return [item.pregunta, item.cuando_si, item.cuando_no]


def _marcadores_crudos(valor: Any) -> set[str]:
    """Los marcadores de todos los textos de un valor del YAML (listas y mapas anidados)."""
    if isinstance(valor, str):
        return marcadores(valor)
    if isinstance(valor, list):
        return {m for v in valor for m in _marcadores_crudos(v)}
    if isinstance(valor, dict):
        return {m for v in valor.values() for m in _marcadores_crudos(v)}
    return set()


def _puntuales(raw: dict[str, Any], err) -> tuple[list[ItemPuntual], list[ItemPuntual]] | None:
    """``debe`` y ``no_debe`` validados (None si alguno tiene errores; cada error va a ``err``)."""
    salida: dict[str, list[ItemPuntual]] = {"debe": [], "no_debe": []}
    problemas: list[str] = []
    for lista, prefijo in (("debe", "d"), ("no_debe", "n")):
        if lista not in raw:
            continue
        valor = raw[lista]
        if not isinstance(valor, list) or not valor:
            problemas.append(f"«{lista}» tiene que ser una lista no vacía de preguntas puntuales (si no hay ninguna, "
                             "quita el campo)")
            continue
        for k, item in enumerate(valor):
            hecho = _item_puntual(item, f"{prefijo}{k + 1}", lista, f"{lista}[{k + 1}]", problemas)
            if hecho is not None:
                salida[lista].append(hecho)
    if "no_debe" in raw and "debe" not in raw:
        problemas.append("no_debe sin debe: toda pregunta juzgada dice también lo que la respuesta tiene que traer "
                         "(debe)")
    preguntas = [t for lista in salida.values() for i in lista for t in _textos_item(i)[0::3]]
    for t in sorted({t for t in preguntas if preguntas.count(t) > 1}):
        problemas.append(f"pregunta puntual repetida: «{t}»")
    for problema in problemas:
        err(problema)
    return None if problemas else (salida["debe"], salida["no_debe"])


def _pregunta(raw: Any, indice: int, errores: list[str]) -> Pregunta | None:
    if not isinstance(raw, dict):
        errores.append(f"preguntas[{indice}]: debe ser un mapa")
        return None
    id_ = raw.get("id")
    if not isinstance(id_, str) or not id_.strip():
        errores.append(f"preguntas[{indice}]: falta id (texto)")
        return None
    id_ = id_.strip()
    n0 = len(errores)

    def err(msg: str) -> None:
        errores.append(f"{id_}: {msg}")

    for extra in sorted(set(raw) - _CAMPOS):
        if extra == "herramientas_esperadas":
            err("herramientas_esperadas ya no existe; usa herramientas_aceptadas (lista de conjuntos)")
        else:
            err(f"campo desconocido «{extra}»")

    tipo = raw.get("tipo")
    if tipo not in TIPOS:
        err(f"tipo inválido {tipo!r}; debe ser uno de {', '.join(TIPOS)}")
    elif id_ in TIPO_POR_ID_VAULT and TIPO_POR_ID_VAULT[id_] != tipo:
        err(f"el tipo de {id_} debe ser {TIPO_POR_ID_VAULT[id_]} (mapeo vault→tipo), no {tipo}")

    if "texto" not in raw:
        err("falta texto (usa null para una pregunta pendiente)")
    texto = raw.get("texto")
    if texto is not None and (not isinstance(texto, str) or not texto.strip()):
        err("texto debe ser una cadena no vacía o null (pendiente)")
        texto = None
    resp = raw.get("respuesta_esperada")
    if resp is not None and not isinstance(resp, str):
        err("respuesta_esperada debe ser texto")
        resp = None
    if texto is not None and not (resp and resp.strip()):
        err("falta respuesta_esperada (la referencia del juez)")

    p = Pregunta(id=id_, tipo=tipo if tipo in TIPOS else "proyecto", texto=texto,
                 respuesta_esperada=resp.strip() if isinstance(resp, str) and resp.strip() else None)

    if "herramientas_aceptadas" in raw:
        ha = raw["herramientas_aceptadas"]
        conjuntos = None
        if isinstance(ha, list):
            conjuntos = [_lista_str(c) for c in ha]
        if conjuntos is None or any(c is None for c in conjuntos):
            err("herramientas_aceptadas debe ser una lista de listas de nombres ([] como elemento = ninguna herramienta)")
        else:
            p.herramientas_aceptadas = conjuntos or [[]]  # [] suelto equivale a [[]]
    if "herramientas_prohibidas" in raw:
        hp = _lista_str(raw["herramientas_prohibidas"])
        if hp is None:
            err("herramientas_prohibidas debe ser una lista de nombres")
        else:
            p.herramientas_prohibidas = hp
    if "espera_negativa" in raw:
        en = raw["espera_negativa"]
        b = _como_bool(en)
        if b is False and tipo == "fuera_de_alcance":
            err("fuera_de_alcance espera negativa: quita espera_negativa o ponla en true/indistinto")
        elif b is not None:
            p.espera_negativa = b
        elif isinstance(en, str) and en.strip().lower() == NEGATIVA_INDISTINTA:
            p.espera_negativa = NEGATIVA_INDISTINTA
        else:
            err(f"espera_negativa debe ser booleano o «{NEGATIVA_INDISTINTA}»")
    if "valores_esperados" in raw:
        ve = raw["valores_esperados"]
        if isinstance(ve, list) and all(isinstance(x, (str, int, float)) and not isinstance(x, bool) for x in ve):
            p.valores_esperados = list(ve)
        else:
            err("valores_esperados debe ser una lista de textos o números")
    if "valores_prohibidos" in raw:
        vp = raw["valores_prohibidos"]
        if isinstance(vp, list) and vp and all((isinstance(x, str) and x.strip())
                                               or (isinstance(x, (int, float)) and not isinstance(x, bool))
                                               for x in vp):
            p.valores_prohibidos = [x.strip() if isinstance(x, str) else x for x in vp]
        else:
            err("valores_prohibidos debe ser una lista no vacía de textos o números")
    if "dato" in raw:
        b = _como_bool(raw["dato"])
        if b is None:
            err("dato debe ser booleano (true/false o sí/no)")
        p.dato = b
    if "provisional" in raw:
        b = _como_bool(raw["provisional"])
        if b is None:
            err("provisional debe ser booleano")
        else:
            p.provisional = b
    if "parametros" in raw:
        pa = raw["parametros"]
        if isinstance(pa, dict) and all(isinstance(k, str) and re.fullmatch(r"\w+", k)
                                        and isinstance(v, (str, int, float)) and not isinstance(v, bool)
                                        for k, v in pa.items()):
            p.parametros = dict(pa)
        else:
            err("parametros debe ser un mapa marcador→valor (el texto usa {marcador})")
    if "criterio_revisor" in raw:
        cr = raw["criterio_revisor"]
        if isinstance(cr, str) and cr.strip():
            p.criterio_revisor = cr.strip()
        else:
            err("criterio_revisor debe ser texto")
    if "conversacion" in raw:
        try:
            conv = _conversacion(raw["conversacion"])
        except ValueError as e:
            err(str(e))
        else:
            if conv is None:
                err("conversacion debe ser una lista de textos o de {rol: usuario|asistente, texto}")
            else:
                p.conversacion = conv
    for campo in ("sesion", "intencion", "origen_pregunta"):
        if campo in raw:
            v = raw[campo]
            if isinstance(v, str) and v.strip():
                setattr(p, campo, v.strip())
            else:
                err(f"{campo} debe ser texto")
    if "falta_insumo" in raw:
        fi = raw["falta_insumo"]
        if isinstance(fi, str) and fi.strip():
            p.falta_insumo = fi.strip()
        else:
            err("falta_insumo debe ser el motivo (texto no vacío), p. ej. «el documento no está en la copia local»")
    if "documentos" in raw:
        d = _lista_str(raw["documentos"])
        if d is None:
            err("documentos debe ser una lista de ids (texto)")
        else:
            p.documentos = d
    if "requiere" in raw:
        rq = raw["requiere"]
        if isinstance(rq, str):
            rq = [rq]
        piezas = _lista_str(rq)
        if piezas is None:
            err("requiere debe ser una cadena o una lista de cadenas")
        else:
            malas = [x for x in piezas if not _pieza_valida(x)]
            if malas:
                err(f"requiere con piezas desconocidas {malas}; válidas: {', '.join(PIEZAS)}, anexo:<archivo>")
            else:
                p.requiere = piezas
    if "debe" in raw or "no_debe" in raw:
        listas = _puntuales(raw, err)
        if listas is not None:
            p.debe, p.no_debe = listas
        sueltos_p = sorted(_marcadores_crudos([raw.get("debe"), raw.get("no_debe")]) - set(p.parametros))
        if sueltos_p:
            err(f"las preguntas puntuales usan {', '.join('{' + m + '}' for m in sueltos_p)} y parametros no lo "
                "define (agrega el marcador a parametros o quita las llaves)")
    if "omitir_generales" in raw:
        og = raw["omitir_generales"]
        if (isinstance(og, dict) and og and all(isinstance(k, str) and isinstance(v, str) and v.strip()
                                                for k, v in og.items())):
            malos = sorted(k for k in og if k not in GENERALES)
            if malos:
                err(f"omitir_generales con nombres desconocidos ({', '.join(malos)}); válidos: {', '.join(GENERALES)}")
            else:
                p.omitir_generales = {k: v.strip() for k, v in og.items()}
        else:
            err("omitir_generales debe ser un mapa no vacío general → motivo (texto), p. ej. "
                "{atiende: «hola» es un saludo, no pide nada}")
    if "etiquetas" in raw:
        et = _lista_str(raw["etiquetas"])
        if et is None or not et:
            err(f"etiquetas debe ser una lista no vacía de nombres; válidos: {', '.join(ETIQUETAS)}")
        else:
            malas = [x for x in et if x not in ETIQUETAS]
            repetidas = sorted({x for x in et if et.count(x) > 1})
            if malas:
                err(f"etiquetas desconocidas ({', '.join(malas)}); válidas: {', '.join(ETIQUETAS)} (el vocabulario "
                    "es cerrado: una nueva se agrega en evaluacion/banco.py, ETIQUETAS)")
            elif repetidas:
                err(f"etiquetas repetidas ({', '.join(repetidas)})")
            else:
                p.etiquetas = et
    textos = [p.texto or "", *(t["texto"] for t in p.conversacion if t["rol"] == "usuario")]
    sueltos = sorted({m for t in textos for m in _MARCADOR.findall(t)} - set(p.parametros))
    if sueltos:
        err(f"el texto usa {', '.join('{' + m + '}' for m in sueltos)} y parametros no lo define "
            "(agrega el marcador a parametros o quita las llaves)")
    for valor in [*p.parametros.values(), *p.valores_esperados]:
        if isinstance(valor, str) and valor.startswith(_PREFIJO_COPIA) and not valor[len(_PREFIJO_COPIA):].startswith("/"):
            err(f"la referencia «{valor}» debe empezar por copia:/<ruta de la API>")
    return p if len(errores) == n0 else None


def cargar_banco_texto(texto: str) -> Banco:
    """Valida un banco en YAML. Lanza ``ErrorBanco`` con todos los problemas."""
    try:
        datos = yaml.safe_load(texto)
    except yaml.YAMLError as exc:
        raise ErrorBanco([f"YAML ilegible: {exc}"]) from exc
    return cargar_banco_datos(datos)


def cargar_banco_datos(datos: Any) -> Banco:
    """Valida un banco ya leído del YAML (mapa con «rubrica» y «preguntas»)."""
    if not isinstance(datos, dict):
        raise ErrorBanco(["la raíz debe ser un mapa con «rubrica» y «preguntas»"])
    errores: list[str] = []
    rubrica = _rubrica(datos.get("rubrica"), errores)
    crudas = datos.get("preguntas")
    preguntas: list[Pregunta] = []
    if not isinstance(crudas, list) or not crudas:
        errores.append("preguntas: debe ser una lista no vacía")
    else:
        vistos: set[str] = set()
        for i, raw in enumerate(crudas):
            p = _pregunta(raw, i, errores)
            id_ = raw.get("id") if isinstance(raw, dict) else None
            if isinstance(id_, str) and id_.strip():
                if id_.strip() in vistos:
                    errores.append(f"{id_.strip()}: id duplicado")
                vistos.add(id_.strip())
            if p is not None:
                preguntas.append(p)
    if errores:
        raise ErrorBanco(errores)
    return Banco(rubrica=rubrica, preguntas=preguntas)


CARPETA_BANCO = Path(__file__).parent / "banco"


def archivos_banco(ruta: str | os.PathLike[str]) -> list[Path]:
    """El YAML del banco, o todos los ``*.yaml``/``*.yml`` de una carpeta (en orden)."""
    ruta = Path(ruta)
    if ruta.is_dir():
        return sorted(p for p in ruta.iterdir()
                      if p.is_file() and p.suffix.lower() in (".yaml", ".yml") and not p.name.startswith("."))
    return [ruta]


def datos_banco(ruta: str | os.PathLike[str]) -> Any:
    """El banco tal como está en el YAML, sin validar: el mapa de un archivo o, en una carpeta, la
    unión de todos (rúbricas unidas por id, preguntas en orden de archivo). Lanza ``ErrorBanco``
    si no hay archivos, si un YAML es ilegible o si dos archivos definen distinto un criterio."""
    archivos = archivos_banco(ruta)
    if not archivos:
        raise ErrorBanco([f"{ruta}: no hay ningún archivo .yaml del banco (copia allí el YAML exportado)"])
    if len(archivos) == 1:
        try:
            return yaml.safe_load(archivos[0].read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ErrorBanco([f"YAML ilegible: {exc}"]) from exc
    rubrica: dict[str, Any] = {}
    preguntas: list[Any] = []
    errores: list[str] = []
    for archivo in archivos:
        try:
            datos = yaml.safe_load(archivo.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            errores.append(f"{archivo.name}: YAML ilegible: {exc}")
            continue
        if not isinstance(datos, dict):
            errores.append(f"{archivo.name}: la raíz debe ser un mapa con «rubrica» y «preguntas»")
            continue
        for criterio in datos.get("rubrica") or []:
            cid = criterio.get("id") if isinstance(criterio, dict) else None
            if not isinstance(cid, str):
                errores.append(f"{archivo.name}: cada criterio de la rubrica necesita un id (texto)")
            elif cid in rubrica and rubrica[cid] != criterio:
                errores.append(f"{archivo.name}: rubrica[{cid}] distinta a la de otro archivo")
            else:
                rubrica[cid] = criterio
        preguntas.extend(datos.get("preguntas") or [])
    if errores:
        raise ErrorBanco(errores)
    return {"rubrica": list(rubrica.values()), "preguntas": preguntas}


def cargar_banco(ruta: str | os.PathLike[str]) -> Banco:
    """Carga un archivo YAML o una carpeta (p. ej. ``evaluacion/banco/``, donde va el YAML
    exportado por colflux-ia). En una carpeta se juntan las preguntas de todos los YAML; las
    rúbricas se unen por id y un criterio repetido con otra definición es un error."""
    return cargar_banco_datos(datos_banco(ruta))


def sha256_banco(ruta: str | os.PathLike[str]) -> str:
    """Huella del banco usado (de todos sus archivos, en orden, byte a byte): cubre también las
    preguntas puntuales del juez. Es la que entra en la huella del juicio."""
    h = hashlib.sha256()
    for archivo in archivos_banco(ruta):
        h.update(archivo.name.encode("utf-8") + b"\0" + archivo.read_bytes() + b"\0")
    return h.hexdigest()


# ---------------------------------------------------------------- huella sin las puntuales

# Campos que solo usa el juez: no cambian lo que se le pregunta al bot ni lo que se mide.
CAMPOS_SOLO_JUEZ = ("debe", "no_debe", "omitir_generales")
# Lo que queda fuera de la huella sin puntuales: los campos del juez y las etiquetas (solo agrupan
# preguntas en el informe). Un banco sin etiquetas da la misma huella que antes de que existieran.
CAMPOS_FUERA_DE_LA_MEDICION = (*CAMPOS_SOLO_JUEZ, "etiquetas", "intencion")

# «intencion» entraba en la huella, y las corridas y los informes guardados la tienen dentro. Para
# seguir reconociéndolos, cada pregunta de esta tabla se sigue calculando con la intención que tenía
# entonces, diga lo que diga hoy el YAML; las demás se calculan sin ella. Así las huellas salen
# idénticas a las guardadas (también para quien las compara directo: ejecutor e informe) y ningún
# cambio de intención las mueve. La tabla está congelada: no se le agregan preguntas nuevas ni se
# corrige cuando cambie una intención.
_INTENCION_ANTERIOR = {
    "fija": "B01 B02 B03 B04 B48 B49 RC2.3 S03",
    "datos": (
        "B05 B06 B07 B08 B09 B10 B11 B12 B13 B14 B15 B16 B17 B18 B19 B20 B21 B22 B23 B24 B25 B26 "
        "B27 B28 B29 B41 B42 B47 B50 B51 B52 B53 B55 L09 RC4.1 S01 S02 S04 V01 V03 V04 V06"),
    "campo": "B30 B31 B32 B33 B45 L02 V02 V05",
    "mixta": "B34 B54 M01 M02 M03 M04 M05 M06 M07 M08",
    "documentos": "B35 B36 B37 B38 B39 B40 L01 L03 L04 L05 L07 L10 S05",
    "fuera": "B43 B44 B46 L06 L08 F01 F02 F03 F04 F05 F06 F07 F08 I01 I02",
    "carga": "RC1.1 RC2.1 RC2.2 RC3.1 RC3.2 I03",
}
INTENCION_EN_HUELLAS_ANTERIORES: dict[str, str] = {
    id_: intencion for intencion, ids in _INTENCION_ANTERIOR.items() for id_ in ids.split()}


def _lo_medido(raw: dict[str, Any]) -> dict[str, Any]:
    """La pregunta tal como entra en la huella sin puntuales."""
    medido = {k: v for k, v in raw.items() if k not in CAMPOS_FUERA_DE_LA_MEDICION}
    id_ = raw.get("id")
    anterior = INTENCION_EN_HUELLAS_ANTERIORES.get(id_.strip()) if isinstance(id_, str) else None
    if anterior is not None:
        medido["intencion"] = anterior
    return medido


def _canonico(valor: Any) -> str:
    return json.dumps(valor, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _sha(valor: Any) -> str:
    return hashlib.sha256(_canonico(valor).encode("utf-8")).hexdigest()


@dataclass
class HuellaSinPuntuales:
    """Huella del banco sin ``CAMPOS_FUERA_DE_LA_MEDICION`` (las puntuales, las etiquetas y la intención): lo que ve el bot y lo que se mide (texto,
    conversación, parámetros, respuesta y valores esperados, herramientas, criterio del revisor,
    tipo…), calculada sobre el YAML leído (comentarios y formato no cuentan). ``preguntas``: la de
    cada pregunta por id (16 caracteres); ``rubrica``: la de la rúbrica del banco (nadie la usa al
    juzgar: cuenta en la global, no en ``cambiadas``)."""
    sha256: str
    preguntas: dict[str, str]
    rubrica: str

    def como_registro(self) -> dict[str, Any]:
        """Lo que guarda la corrida en ``corrida.banco``."""
        return {"sha256_sin_puntuales": self.sha256,
                "huellas_sin_puntuales": {"rubrica": self.rubrica, "preguntas": dict(self.preguntas)}}


def huella_sin_puntuales(ruta: str | os.PathLike[str]) -> HuellaSinPuntuales:
    """``HuellaSinPuntuales`` del banco de ``ruta``. Agregar, corregir o quitar preguntas
    puntuales, etiquetas o intención no la cambia; cambiar la respuesta esperada, un valor o el texto, sí."""
    datos = datos_banco(ruta)
    if not isinstance(datos, dict):
        raise ErrorBanco(["la raíz debe ser un mapa con «rubrica» y «preguntas»"])
    preguntas: list[Any] = []
    por_id: dict[str, str] = {}
    for raw in datos.get("preguntas") or []:
        limpia = _lo_medido(raw) if isinstance(raw, dict) else raw
        preguntas.append(limpia)
        id_ = raw.get("id") if isinstance(raw, dict) else None
        if isinstance(id_, str) and id_.strip():
            por_id[id_.strip()] = _sha(limpia)[:16]
    rubrica = datos.get("rubrica")
    return HuellaSinPuntuales(sha256=_sha({"rubrica": rubrica, "preguntas": preguntas}), preguntas=por_id,
                              rubrica=_sha(rubrica)[:16])


def registro_banco(ruta: str | os.PathLike[str], banco: Banco) -> dict[str, Any]:
    """Lo que la corrida guarda de su banco: ruta, huella completa, huella sin las puntuales (la
    global y la de cada pregunta) y cuántas preguntas tiene."""
    return {"ruta": str(ruta), "sha256": sha256_banco(ruta), **huella_sin_puntuales(ruta).como_registro(),
            "preguntas": len(banco.preguntas)}


class BancoNoVerificable(ValueError):
    """El banco indicado como el de la corrida no tiene la huella que registró la corrida."""


@dataclass
class ComparacionBanco:
    """Cómo se compara el banco de ahora con el de la corrida.

    ``coincide``: True si lo que se mide es igual (el mismo archivo, o solo cambiaron las
    puntuales); False si cambió; None si la corrida no registra ninguna huella. ``cambiadas``: las
    preguntas cuya parte medida cambió o ya no están (None si no se puede saber: corrida vieja sin
    huellas por pregunta y sin el banco de la corrida). ``nuevas``: las que el banco de ahora tiene
    y el de la corrida no (la corrida no las corrió). ``fuente``: de dónde salió la huella de la
    corrida («identico», «corrida», «banco_de_la_corrida» o «ninguna»)."""
    sha256_actual: str
    sha256_corrida: str | None
    sin_puntuales_actual: str
    sin_puntuales_corrida: str | None
    coincide: bool | None
    fuente: str
    cambiadas: list[str] | None = None
    nuevas: list[str] = field(default_factory=list)

    @property
    def identico(self) -> bool:
        return self.sha256_corrida is not None and self.sha256_actual == self.sha256_corrida

    def cambiadas_en(self, ids: list[str] | set[str]) -> list[str] | None:
        """Las ``cambiadas`` que están entre ``ids`` (las preguntas que corrió la corrida)."""
        if self.cambiadas is None:
            return None
        return [i for i in self.cambiadas if i in set(ids)]


def comparar_con_corrida(info_corrida: dict[str, Any], ruta_actual: str | os.PathLike[str],
                         banco_de_la_corrida: str | os.PathLike[str] | None = None) -> ComparacionBanco:
    """Compara el banco de ``ruta_actual`` con el que registra la corrida (``corrida.banco``).

    Si la corrida guardó la huella sin puntuales, se usa esa. Si no (corridas anteriores a esa
    huella), ``banco_de_la_corrida`` es una copia del banco con que se corrió (p. ej. sacada de git):
    se comprueba que su huella completa sea la que registró la corrida (si no, lanza
    ``BancoNoVerificable``) y se le calcula la huella sin puntuales."""
    actual = huella_sin_puntuales(ruta_actual)
    sha_actual = sha256_banco(ruta_actual)
    sha_corrida = info_corrida.get("sha256") or None
    base = dict(sha256_actual=sha_actual, sha256_corrida=sha_corrida, sin_puntuales_actual=actual.sha256)
    if sha_corrida and sha_corrida == sha_actual:
        return ComparacionBanco(**base, sin_puntuales_corrida=actual.sha256, coincide=True, fuente="identico",
                                cambiadas=[])
    guardadas = info_corrida.get("huellas_sin_puntuales") or {}
    sin_puntuales = info_corrida.get("sha256_sin_puntuales") or None
    fuente = "corrida"
    if not sin_puntuales and banco_de_la_corrida is not None:
        sha_dado = sha256_banco(banco_de_la_corrida)
        if not sha_corrida or sha_dado != sha_corrida:
            raise BancoNoVerificable(
                f"el banco {banco_de_la_corrida} no es el de la corrida (su huella es {sha_dado[:12]}…, la corrida "
                f"registra {(sha_corrida or 'ninguna')[:12]}…)")
        anterior = huella_sin_puntuales(banco_de_la_corrida)
        sin_puntuales, fuente = anterior.sha256, "banco_de_la_corrida"
        guardadas = {"rubrica": anterior.rubrica, "preguntas": anterior.preguntas}
    if not sin_puntuales:
        return ComparacionBanco(**base, sin_puntuales_corrida=None, coincide=None if not sha_corrida else False,
                                fuente="ninguna")
    if sin_puntuales == actual.sha256:
        return ComparacionBanco(**base, sin_puntuales_corrida=sin_puntuales, coincide=True, fuente=fuente,
                                cambiadas=[])
    antes = guardadas.get("preguntas") if isinstance(guardadas.get("preguntas"), dict) else None
    cambiadas = None if antes is None else [i for i, h in antes.items() if actual.preguntas.get(i) != h]
    nuevas = [] if antes is None else [i for i in actual.preguntas if i not in antes]
    return ComparacionBanco(**base, sin_puntuales_corrida=sin_puntuales, coincide=False, fuente=fuente,
                            cambiadas=cambiadas, nuevas=nuevas)
