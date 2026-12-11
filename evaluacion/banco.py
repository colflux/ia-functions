"""Cargador y validador del banco de preguntas (YAML).

Solo depende de PyYAML y de la biblioteca estándar: no importa nada de ``app``.
El formato está descrito en ``evaluacion/README.md``.
"""

from __future__ import annotations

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
    **{f"L{n:02d}": "limite" for n in (1, 2, 3, 4, 5, 6, 7, 9, 10)},
    "B45": "limite",
    "L08": "fuera_de_alcance",
}

PIEZAS = ("wiki", "diccionario", "datos_api", "sesion_reportador", "telegram_grupo")
PREFIJO_ANEXO = "anexo:"

# Valores de espera_negativa: True (se espera negativa), False (se espera respuesta)
# o «indistinto» (se acepta responder o redirigir; p. ej. B44). En fuera_de_alcance el
# campo ausente equivale a True y un False explícito es error del banco (el chequeo
# automático y el juez leen lo mismo: ``rubrica.negativa_esperada``).
NEGATIVA_INDISTINTA = "indistinto"

# Marcador del texto que se llena con ``parametros`` (el ejecutor usa el mismo patrón).
_MARCADOR = re.compile(r"\{(\w+)\}")
_PREFIJO_COPIA = "copia:"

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

    @property
    def pendiente(self) -> bool:
        return self.texto is None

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
}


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


def cargar_banco(ruta: str | os.PathLike[str]) -> Banco:
    """Carga un archivo YAML o una carpeta (p. ej. ``evaluacion/banco/``, donde va el YAML
    exportado por colflux-ia). En una carpeta se juntan las preguntas de todos los YAML; las
    rúbricas se unen por id y un criterio repetido con otra definición es un error."""
    archivos = archivos_banco(ruta)
    if not archivos:
        raise ErrorBanco([f"{ruta}: no hay ningún archivo .yaml del banco (copia allí el YAML exportado)"])
    if len(archivos) == 1:
        return cargar_banco_texto(archivos[0].read_text(encoding="utf-8"))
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
    return cargar_banco_datos({"rubrica": list(rubrica.values()), "preguntas": preguntas})


def sha256_banco(ruta: str | os.PathLike[str]) -> str:
    """Huella del banco usado (de todos sus archivos, en orden)."""
    import hashlib

    h = hashlib.sha256()
    for archivo in archivos_banco(ruta):
        h.update(archivo.name.encode("utf-8") + b"\0" + archivo.read_bytes() + b"\0")
    return h.hexdigest()
