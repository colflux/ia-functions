"""Registrar una medición dictada: quién puede, sin suponer la unidad y sin perder lo ya dicho.

Regla de roles: todos consultan, y solo con sesión de nivel reportador se registra. La propuesta la arma
registrar_medicion y la guarda el código tras «confirmo»; aquí no se guarda ni se confirma nada.

- `dictado_con_sesion` (pasos): sin sesión, un dictado recibe el aviso sin llamar a ningún modelo.
- `seguimiento_de_registro` (antes): «fue de día» sigue un registro; le recuerda al modelo lo ya dicho.
- `unidad_completa` (ajustes): si la persona no dijo por área y por tiempo, la unidad se pide.
- `confirmo_con_propuesta` (salida): no se pide «confirmo» si la herramienta no preparó la propuesta.
- `exigir_registro` (opción del agente): cuándo toca volver a pedirle al modelo que llame a la herramienta.
  El reintento lo lleva el orquestador.
"""
import re
import unicodedata
from dataclasses import replace
from typing import Any

from app.domain.arquitectura.catalogo import HERRAMIENTA_DE_CARGA
from app.domain.services.piezas.dictado import (
    _INTERROGATIVA, es_dictado_evidente, es_orden_de_registrar, inicia_registro, plano,
)
from app.domain.services.piezas.frases import quitar_frases
from app.domain.services.piezas.oferta_excel import OFERTA_EXCEL
from app.domain.services.piezas.turno import Ajuste, PasoEntrada, PasoPrevio, PasoSalida, Responder, Turno
from app.domain.services.piezas.unidad import base_dicha, dijo_la_unidad, unica_completa

AVISO_SESION = ("Para registrar mediciones tienes que iniciar sesión en la plataforma con una cuenta de nivel "
                "reportador. No se guardó nada: cuando inicies sesión, vuelve a escribirme la medición.")
AVISO_SIN_PROPUESTA = ("Todavía no hay una medición lista para guardar. Si los datos están bien, escribe «regístralo»; "
                       "si falta o cambia algo (sitio, fecha, gas, valor con su unidad completa, o si fue de día o de "
                       "noche), escríbelo también.")
AVISO_UNIDAD = ("La persona no ha dicho la unidad completa, por área y por tiempo, así que no se tomó. No la supongas: "
                "pregúntale si es µmol/m²/s, nmol/m²/s o g/m²/h.")
INDICACION_REGISTRO = f"""\
Ibas a responder sin llamar a {HERRAMIENTA_DE_CARGA}. Si la persona está registrando una medición, llámala ahora con todo \
lo que ha dicho, en este mensaje y en los anteriores, aunque falten datos o el sitio no sea claro: ella dice si el sitio \
existe, si hay varios con ese nombre, si hacen falta coordenadas y qué falta. No preguntes nada de eso por tu cuenta ni \
completes datos. Después pregunta solo lo que ella diga. Si la persona canceló o habla de otra cosa, no la llames y \
respóndele."""
MAX_CARACTERES_DICHO = 300  # de cada mensaje anterior que se le recuerda al modelo

# Una respuesta del chat que deja el registro abierto: pide algún dato, muestra el resumen para «confirmo» o
# dice que falta la sesión.
_PIDE = re.compile(r"\?|\b(?:dime|digame|indica\w*|falta\w*|necesito|escrib\w*|cuentame|especifica\w*|confirm\w+)\b")
_DATO = re.compile(r"\b(?:noche|unidad|sitio|fecha|que dia|cuando|gas|valor|coordenadas|confirmo)\b")
_FALTA_SESION = re.compile(r"\bregistrar mediciones\b.{0,80}\b(?:sesion|reportador)\b")
# Y lo que la distingue de una que pregunta de qué sitio quiere los datos.
_DE_REGISTRO = re.compile(r"\bdia o (?:\w+ ){0,2}noche\b|\bnoche o (?:\w+ ){0,2}dia\b"
                          r"|\b(?:registrar|anotar|guardar)(?:l[ao]s?)?\b|\bconfirmo\b")
_AFIRMA = re.compile(r"\W*(?:si|correcto|exacto|es[ao]|claro|asi es|ok|dale|listo)\b")

_PIDE_CONFIRMO = re.compile(r"\bconfirmo\b")
_COMO_SE_PIDE = re.compile(r"\b(?:escrib\w*|respond\w*|contest\w*|envi\w*|digit\w*|teclea\w*|pon|di|diga|guard\w*"
                           r"|registr\w*|anot\w*)\b")
_PIDE_CONFIRMAR = re.compile(r"\bconfirm(?:a|as|e|es|ar|arl[ao]|ame|eme|arme)\b")

# Lo que dice quien ya no quiere registrar. «Se me olvidó: fue de noche» y «no, fue de noche» no son eso.
_CANCELA = re.compile(
    r"\bcancel\w*|\b(?:anul|borr|elimin|descart)[ae](?:l[oa]s?|mos)?\b"
    r"|\bolvid(?:a|[ae](?:l[oa]s?|te|se|mos))\b|\bdej(?:a|e|emos)l[oa]\b"
    r"|\b(?:mejor|ya) no\b(?!\s+(?:fue|era|es|hay|habia)\b)|\bcambie de (?:idea|opinion)\b"
    r"|\bno (?:(?:l[oa]s?|me l[oa]s?) )?(?:quiero|(?:registr|guard|anot|apunt)(?:es?|ar)|hagas|sigas|sigamos)\b"
    r"|\b(?:mejor|sigo|seguimos|l[oa] hago|te (?:digo|aviso|cuento)) (?:luego|despues|mas tarde|otro dia|manana)\b"
    r"|\b(?:luego|despues|mas tarde) (?:te|l[oa]|sigo|seguimos)\b")
# Un mensaje que no trae ningún dato ni pide registrar.
_SIN_DATO = re.compile(r"\W*(?:(?:(?:no|ok|okay|listo|bueno|vale|perfecto)\W+)?(?:(?:muchas|mil) )?gracias|no|nada(?: mas)?"
                       r"|no (?:l[oa] )?(?:se|recuerdo)|no me acuerdo|ni idea|hola|espera(?:me)?|un momento)\W*")
# Empieza preguntando o pidiendo otra cosa, aunque no traiga tildes ni signos.
_OTRA_COSA = re.compile(
    r"\W*(?:(?:y|pero|mejor|ahora|entonces|hola|oye|ok|listo|bueno|antes|primero)\W+)*"
    r"(?:cual(?:es)?|cuant[oa]s?|como|donde|quien(?:es)?|por que|que (?:es|son|significa|dice|hay|datos|mediciones|sitios)"
    r"|dime|dame|cuentame|hablame|muestra\w*|busca\w*|explica\w*|consulta\w*|compara\w*|lista(?:me)?|descarga\w*"
    r"|(?:quiero|quisiera|necesito) (?:saber|ver|consultar|descargar))\b")
# «¿La puedes registrar?» pregunta, y es el pedido de registrarla. «¿Puedo registrar?», no.
_PIDE_REGISTRAR = re.compile(r"\b(?:puedes?|podrias?|me ayudas? a) (?:registr|anot|apunt|guard)ar"
                             r"|\b(?:me|nos) l[oa]s? (?:registr|anot|apunt|guard)as\b")


def exige_la_herramienta(turno: Turno) -> bool:
    """Si a este mensaje no se le puede contestar sin haber llamado a la herramienta que prepara la medición:
    hay sesión, el agente la tiene, no la ha usado, y la persona no cancela ni habla de otra cosa. Que quiere
    registrar ya lo dijo la ruta; aquí se descarta lo que claramente no es eso."""
    if not turno.con_sesion or HERRAMIENTA_DE_CARGA in turno.herramientas_usadas \
            or HERRAMIENTA_DE_CARGA not in {t.name for t in turno.disponibles}:
        return False
    llano = " ".join(plano(turno.texto).split())
    if _CANCELA.search(llano) or _SIN_DATO.fullmatch(llano) or _OTRA_COSA.match(llano):
        return False
    pregunta = _INTERROGATIVA.search(unicodedata.normalize("NFC", turno.texto).lower())
    return not pregunta or bool(_PIDE_REGISTRAR.search(llano))


def _enlaces(turno: Turno) -> list[tuple[str, str]]:
    """Los (mensaje, respuesta) anteriores del registro que sigue este mensaje, del más reciente al más
    antiguo. Vacío si no sigue ninguno, o si el historial no es de quien escribe."""
    if turno.sin_conversacion_propia:
        return []
    enlaces: list[tuple[str, str]] = []
    siguiente = turno.texto
    for pregunta, respuesta in reversed(_pares(turno)):
        if not (_sigue_abierto(respuesta) or es_orden_de_registrar(siguiente)):
            break
        enlaces.append((pregunta, respuesta))
        siguiente = pregunta
    es_registro = es_orden_de_registrar(turno.texto) or any(
        inicia_registro(pregunta) or _DE_REGISTRO.search(_sin_oferta(respuesta)) for pregunta, respuesta in enlaces)
    return enlaces if es_registro else []


def _pares(turno: Turno) -> list[tuple[str, str]]:
    mensajes = turno.historial
    return [(m.text or "", r.text or "") for m, r in zip(mensajes, mensajes[1:])
            if m.role == "user" and r.role == "assistant"]


def _sigue_abierto(respuesta: str) -> bool:
    texto = _sin_oferta(respuesta)
    return bool((_PIDE.search(texto) and _DATO.search(texto)) or _FALTA_SESION.search(texto))


def _sin_oferta(respuesta: str) -> str:
    return plano(respuesta.replace(OFERTA_EXCEL, " "))  # también pregunta por gases, fechas y sitios


def _textos_del_registro(turno: Turno) -> list[str]:
    """Lo que ha dicho la persona de esta medición. Un dictado completo empieza otra: lo anterior a él no
    cuenta. Un «sí» a «¿la unidad es nmol/m²/s?» es haberla dicho."""
    textos, siguiente = [turno.texto], turno.texto
    for pregunta, respuesta in _enlaces(turno):
        if es_dictado_evidente(siguiente):
            break
        unidad = unica_completa(respuesta)
        if unidad and "unidad" in plano(respuesta) and _AFIRMA.match(plano(siguiente)):
            textos.append(unidad)
        textos.append(pregunta)
        siguiente = pregunta
    return textos


class DictadoConSesion(PasoEntrada):
    def decidir(self, turno: Turno) -> Responder | None:
        if turno.con_sesion or not (es_dictado_evidente(turno.texto) or es_orden_de_registrar(turno.texto)):
            return None
        return Responder(AVISO_SESION)


class SeguimientoDeRegistro(PasoPrevio):
    """«fue de día» no se parece a ninguna herramienta, y el modelo mandaba solo el dato nuevo. Lo dicho sale
    del historial completo: el que ve el modelo puede venir recortado."""

    def preparar(self, turno: Turno) -> None:
        enlaces = _enlaces(turno)
        if not enlaces or HERRAMIENTA_DE_CARGA not in {t.name for t in turno.disponibles}:
            return
        turno.declarar.append(HERRAMIENTA_DE_CARGA)
        dicho = " | ".join(f"«{pregunta[:MAX_CARACTERES_DICHO]}»" for pregunta, _ in reversed(enlaces))
        aviso = (f"\n\n(La persona está registrando una medición. Antes dijo: {dicho}. Si este mensaje trae un dato que "
                 f"faltaba, una corrección o el pedido de registrarla, llama a {HERRAMIENTA_DE_CARGA} con todos los "
                 "datos juntos, los de antes y los de ahora, sin completar ninguno por tu cuenta. Si cancela o habla "
                 "de otra cosa, no la llames.)")
        ultimo = max(i for i, m in enumerate(turno.mensajes) if m.role == "user")
        turno.mensajes[ultimo] = replace(turno.mensajes[ultimo], text=turno.mensajes[ultimo].text + aviso)


class UnidadCompleta(Ajuste):
    def revisar_argumentos(self, turno: Turno, herramienta: str,
                           argumentos: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        if herramienta != HERRAMIENTA_DE_CARGA or not argumentos.get("unidad") \
                or dijo_la_unidad(argumentos["unidad"], _textos_del_registro(turno)):
            return argumentos, None
        turno.unidad_a_medias = base_dicha(argumentos["unidad"], _textos_del_registro(turno))
        return {c: v for c, v in argumentos.items() if c != "unidad"}, AVISO_UNIDAD


class ConfirmoConPropuesta(PasoSalida):
    """Quita la petición de «confirmo» que el modelo escribe por su cuenta. Solo vale la propuesta de este
    mensaje: con una anterior pendiente, «confirmo» guardaría aquella y no lo que la persona acaba de leer."""

    def aplicar(self, turno: Turno, respuesta: str) -> str:
        if turno.propuesta:
            return respuesta
        uso_la_herramienta = HERRAMIENTA_DE_CARGA in turno.herramientas_usadas
        registrando = uso_la_herramienta or inicia_registro(turno.texto) or bool(_enlaces(turno))

        def la_pide(frase: str) -> bool:
            frase = plano(frase)
            if _PIDE_CONFIRMO.search(frase):
                return registrando or bool(_COMO_SE_PIDE.search(frase))
            # «¿Confirmas los datos?»: fuera de un registro puede ser cualquier otra pregunta.
            return registrando and bool(_PIDE_CONFIRMAR.search(frase))

        limpia = quitar_frases(respuesta, la_pide)
        if limpia == quitar_frases(respuesta, lambda _: False):
            return respuesta
        # Lo que queda ya pide lo que dijo la herramienta. Y si no se está registrando nada, «no se guardó nada» sobra:
        # se le decía a quien solo preguntó si hay mediciones.
        if limpia and (uso_la_herramienta or not registrando):
            return limpia
        return f"{limpia}\n\n{AVISO_SIN_PROPUESTA if turno.con_sesion else AVISO_SESION}".strip()
