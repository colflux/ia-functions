"""Quita cuatro cosas que el modelo pone sin que ninguna herramienta se las haya dado, aunque se le pide no hacerlo.

- Un contacto o un trámite: ante «¿cómo me inscribo al diplomado?» decía que había un formulario, o que la inscripción
  se gestionó en la página, y la wiki no habla de eso. Vale para cualquier curso, encuentro o convocatoria: se queda si
  lo nombra alguna herramienta o una respuesta anterior, y también decir que no se encontró. Lo que se contesta sin
  consultar nada no se toca: es una respuesta fija («escribe tu correo»).
- Una cifra supuesta para un lugar sin datos: tras decir que en Caldas no hay, seguía con «probablemente esté alrededor
  de 9,7 %», que es de otros sitios. Solo si ninguna consulta de datos trajo algo.
- Que unos valores son típicos o habituales de un lugar, si ninguna herramienta lo dice: «0,01-0,17, valores típicos
  para la zona». Un dato medido no dice qué es lo normal allí.
- Que una expresión «se parece a» ella misma: sin un término parecido, repetía lo que escribió la persona."""
import json
import re
from typing import Any

from app.domain.services.piezas.dictado import plano
from app.domain.services.piezas.frases import quitar_frases
from app.domain.services.piezas.turno import PasoSalida, Turno

SIN_CONTACTO = "No encontré en las fuentes del proyecto los pasos ni un contacto para eso."
PIDE_SIN_INVENTAR = ("Lo que escribiste da por hecho un trámite o un contacto que ninguna fuente trae. Responde de nuevo: di que no "
                     "encontraste cómo hacerlo y cuenta lo que las fuentes sí dicen de lo que preguntan (qué es, cuándo, "
                     "dónde). No menciones formularios, páginas de inscripción, correos, cupos ni aperturas que no aparezcan "
                     "en ellas. Un taller, un ejercicio o una actividad que cuenten las fuentes es algo que se hizo, "
                     "no instrucciones para quien pregunta.")
_CASI_VACIA = 8  # palabras: con menos, sin contar la cita de la fuente, no queda nada útil
_MIN_PALABRAS = 5  # las que debe tener lo que se conserva de una frase para que se entienda sola
_DE_DATOS = ("consultar_mediciones", "consultar_ultima_medicion", "consultar_promedio", "consultar_datos_campo")
_CONTACTO = re.compile(r"\bformularios?\b|\bcorreos?\b|\be-?mails?\b|\btel[eé]fonos?\b|\bwhatsapp\b"
                       r"|\bdatos de contacto\b|\S+@\S+\.\w+", re.IGNORECASE)
# Por su raíz: «inscribirte» tiene fuente si la herramienta trae «inscripción».
_TRAMITE = re.compile(r"\b(inscri|matr[ií]cul|postul|convocatoria|cupos?\b|requisitos?\b|costos?\b|precios?\b|gratuit"
                      r"|gratis\b|becas?\b)\w*", re.IGNORECASE)
_GIRO = re.compile(r";|,?\s(?:pero|aunque|sin embargo|no obstante)\b,?", re.IGNORECASE)
_SOLO_MARCA = re.compile(r"\s*(?:[-•*–]|\d+[.)])\s*")
_PASO = re.compile(r"^\s*\d+[.)]\s", re.MULTILINE)
_DIRECCION = re.compile(r"https?://\S+|\b[\w-]+(?:\.[\w-]+)+/\S*")
# Decir que no se sabe. «La inscripción aún no está abierta» no lo es: afirma algo.
_NO_SABE = re.compile(r"\b(?:no|ni|tampoco)\s(?:(?:se|me|te|lo|la|los|las|le|hay|he|ha|han)\s)*(?:encontr|hay\b|teng|tien|"
                      r"dispon|cuent|tra(?:e|igo)|indic|detall|mencion|aparec|especific|explic|dic|inclu|public|figur|pued|"
                      r"registr|describ|inform|d(?:a|an|oy)\b|un\b|una\b|es\sposible)|\bsin\s(?:informaci|dato|detall|un)"
                      r"|\bno\shay\b", re.IGNORECASE)
_SUPONE = re.compile(r"\b(?:probablemente|posiblemente|seguramente|es probable|es posible que|cabe esperar|sugieren?"
                     r"|se puede (?:suponer|estimar|inferir)|podr[ií]a (?:estar|ser|tener|rondar))\b", re.IGNORECASE)

_SE_PARECE_A = re.compile(r",?\s*(?:pero |y )?se parece a\s*[«“\"]([^»”\"]+)[»”\"]", re.IGNORECASE)
_TIPICO = re.compile(r"\b(t[ií]pic|habitual|usual)\w*\s+(?:para|en|de|del)\s+(?:(?:la|el|los|las|est[ae]|es[ae])\s+)?"
                     r"(?:zona|lugar|sitio|municipio|vereda|regi[oó]n|departamento|ecosistema)\b", re.IGNORECASE)


class SoloConFuente(PasoSalida):
    def al_usar_herramienta(self, turno: Turno, nombre: str, argumentos: dict[str, Any],
                            resultado: dict[str, Any]) -> None:
        if nombre in _DE_DATOS:
            turno.consultas_con_datos.append(not (resultado.get("sin_datos") or "error" in resultado))

    def pedir_de_nuevo(self, turno: Turno, respuesta: str) -> str | None:
        """Si al quitar lo inventado no queda casi nada, o quedan unos pasos a medias («1, 2, 4»), el modelo la escribe otra vez: en una sola frase iban lo
        inventado y lo que sí está en la wiki, y se perdía todo."""
        fuente = _lo_consultado(turno)
        limpia = respuesta if fuente is None else _sin_inventos(respuesta, fuente)
        if limpia == respuesta or (len(_sin_citas(limpia).split()) >= _CASI_VACIA
                                   and not _perdio_un_paso(respuesta, limpia)):
            return None
        return PIDE_SIN_INVENTAR

    def aplicar(self, turno: Turno, respuesta: str) -> str:
        fuente = _lo_consultado(turno)
        if fuente is None:
            return respuesta

        limpia = _sin_inventos(respuesta, fuente)
        if limpia != respuesta:
            # «(Información de la wiki).» sola no dice nada, y unos pasos incompletos engañan.
            limpia = limpia if _sin_citas(limpia) and not _perdio_un_paso(respuesta, limpia) else ""
            # Si ya dice que no lo encontró, no se repite.
            respuesta = limpia if _NO_SABE.search(limpia) else f"{limpia} {SIN_CONTACTO}".strip()
        respuesta = _SE_PARECE_A.sub(lambda m: "" if _palabras(m[1]) <= _palabras(turno.texto) else m[0], respuesta)
        if turno.consultas_con_datos:
            respuesta = _sin_tipicos(respuesta, fuente)
        if turno.consultas_con_datos and not any(turno.consultas_con_datos):
            # Con una cifra: «probablemente aún no se ha medido» no supone ningún valor.
            respuesta = quitar_frases(respuesta, lambda f: bool(_SUPONE.search(f) and re.search(r"\d", f))) or respuesta
        return respuesta


def _palabras(texto: str) -> set[str]:
    return set(re.findall(r"\w+", plano(texto)))


def _lo_consultado(turno: Turno) -> str | None:
    """Lo que trajeron las herramientas y lo que ya se respondió; None si no se consultó nada. Lo que escribe la
    persona no es fuente: que pregunte por la inscripción no dice cómo se hace."""
    consultado = [json.dumps(m.tool_result, ensure_ascii=False, default=str) for m in turno.mensajes if m.role == "tool"]
    if not consultado:
        return None
    return "\n".join([*consultado, *(m.text or "" for m in turno.historial if m.role == "assistant")]).lower()


def _sin_citas(respuesta: str) -> str:
    """Sin «(Información de la wiki)», «Fuente: …» ni «Según la wiki de COLFLUX.»: lo que de verdad dice."""
    sin_parentesis = re.sub(r"\([^)]*\)", " ", respuesta)
    return re.sub(r"(?im)(?:^|(?<=[.\s]))(?:fuentes?:|seg[uú]n (?:la|las|el) )[^.,\n]*(?:\.|$)", " ",
                  sin_parentesis).strip(" .\n")


def _perdio_un_paso(respuesta: str, limpia: str) -> bool:
    return len(_PASO.findall(limpia)) < len(_PASO.findall(respuesta))


def _sin_tipicos(respuesta: str, fuente: str) -> str:
    """Si va entre comas quita solo esa parte: «son de 0,17, valores típicos para la zona» conserva la cifra."""
    def sobra(texto: str) -> bool:
        dicho = _TIPICO.search(texto)
        return bool(dicho and dicho[1].lower() not in fuente and not _NO_SABE.search(texto))

    # La coma con espacio: la de «0,17» no separa nada.
    sin_parte = re.sub(r",\s[^,.;\n]*", lambda m: "" if sobra(m[0]) else m[0], respuesta)
    return quitar_frases(sin_parte, sobra) or respuesta


def _sin_inventos(respuesta: str, fuente: str) -> str:
    """La respuesta sin las frases que nombran un contacto o un trámite que la fuente no trae. De «El curso es en
    septiembre y la inscripción se hizo en la página» queda lo que va antes de la «y»."""
    lineas, quito = [], False
    for linea in respuesta.splitlines():
        frases = []
        for frase in re.split(r"(?<=[.?!])\s+", linea):
            desde = _donde_inventa(frase, fuente)
            if desde is None:
                frases.append(frase)
                continue
            quito = True
            antes = frase[:max(frase.rfind(union, 0, desde) for union in (" y ", "; ")) + 1].rstrip(" ,;")
            if len(antes.split()) >= _MIN_PALABRAS:
                frases.append(f"{antes}.")
            # «…, pero no se especifican los pasos»: decir que no se sabe se conserva.
            giro = _GIRO.search(frase, desde)
            despues = frase[giro.end():].strip() if giro else ""
            if _NO_SABE.search(despues) and _donde_inventa(despues, fuente) is None:
                frases.append(despues[0].upper() + despues[1:])
        nueva = " ".join(frases)
        if nueva == linea or not _SOLO_MARCA.fullmatch(nueva):  # sin dejar un «2.» vacío
            lineas.append(nueva)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lineas)).strip() if quito else respuesta


def _donde_inventa(frase: str, fuente: str) -> int | None:
    """Dónde empieza el primer contacto o trámite sin fuente que la frase da por cierto."""
    # «…/requisitos/funcionalidades/» es una dirección, no un requisito. Con espacios, para no mover las posiciones.
    frase = _DIRECCION.sub(lambda m: " " * len(m[0]), frase)
    sin_fuente = [m for m in _CONTACTO.finditer(frase) if m[0].lower() not in fuente]
    sin_fuente += [m for m in _TRAMITE.finditer(frase) if m[1].lower() not in fuente]
    return min((m.start() for m in sin_fuente if not _dice_que_no_sabe(frase, m)), default=None)


def _dice_que_no_sabe(frase: str, nombrado: re.Match) -> bool:
    """«No encontré el costo ni los requisitos» o «la inscripción no se detalla». Un «pero» cambia de idea: en «la
    inscripción se hizo en la página, pero no se dan los pasos», lo primero se afirma."""
    for niega in _NO_SABE.finditer(frase):
        if niega.start() < nombrado.start():
            if not _GIRO.search(frase, niega.end(), nombrado.start()):
                return True
        elif not re.search(rf"{_GIRO.pattern}|\sy\s", frase[nombrado.end():niega.start()], re.IGNORECASE):
            return True
    return False
