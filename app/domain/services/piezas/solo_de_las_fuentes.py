"""Lo que se responde sale de las fuentes: datos, diccionario, wiki y documentos. Nada de memoria.

A «producción de biomasa por departamento» contestaba bien que no hay datos, y seguía con «En general, los morichales, con
su vegetación de manglar…», que no lo dice nadie y además es falso. Aclarar que era conocimiento general no lo arregla.

Cada frase se compara con lo que trajeron las herramientas, la conversación y las instrucciones. Si pocas de sus palabras
están allí, no tiene respaldo:

- se le muestran esas frases al modelo y se le pide, una vez, escribir la respuesta con lo que sí traen las fuentes;
- si vuelve a ponerlas, se quitan. Si no queda nada útil, se dice que no se encontró.

Se comparan los comienzos de las palabras, para que «emiten» encuentre «emisión» y decirlo con otras palabras no cuente
como inventar. No se toca una frase que dice que algo no se encontró, la que ofrece ayuda, pregunta o explica cómo registrar,
la que cuenta hace cuánto es un dato, ni la que trae cifras si todas están en la fuente. Al registrar una medición no se revisa."""
import json
import re

from app.domain.services.piezas.dictado import plano
from app.domain.services.piezas.frases import quitar_frases
from app.domain.services.piezas.turno import PasoSalida, Turno

NO_ESTA = "No encontré esa información en las fuentes de COLFLUX."
INDICACION = """\
Escribe la respuesta otra vez. Esto que ibas a decir no está en lo que trajeron tus herramientas:
{frases}
Quítalo, y no lo cambies por otra explicación de memoria, aunque sea cierta o aclares que es general. Quédate con lo que sí \
traen, con sus cifras y su fuente, y cuéntalo en orden: primero la respuesta y después lo que ayuda a entenderla. Si lo que \
preguntan no está, dilo en una frase. No menciones esta corrección."""
_RAIZ = 5          # letras del comienzo de una palabra que se comparan
_MIN_PALABRAS = 6  # con menos no se puede juzgar una frase
_CASI_VACIA = 8
_NO_SABE = re.compile(r"\b(?:no|ni|tampoco|ningun\w*)\b[^.;\n]{0,30}\b(?:encontr|hay\b|tien|tengo|trae|aparec|registr|mencion|explic|"
                      r"detall|indic|dice|incluy|cuent|dispon|consult|mide|descri|present)\w*|\bsin (?:datos|informacion|mediciones)\b")
_OFRECE = re.compile(r"\b(?:puedo|quieres|puedes (?:dict|contar|decir|escrib|pregunt)\w*|dict\w+|registrarl[ao]s?|hace (?:casi |mas de |unos )?\w+ (?:anos?|meses|dias)|si (?:quieres|necesitas|me|te)|dime|avisame|indicame|te ayudo|escribe)\b")
_GENERAL = re.compile(r"\ben general\b|\bpor lo general\b|\bgeneralmente\b|\bsuelen?\b|\bconocimiento general\b|\bse sabe que\b"
                      r"|\btipicamente\b|\ben terminos generales\b")
_LO_ADMITE = re.compile(r"\b(?:es|son|sale|viene|parte)\w*\b[^.\n]{0,30}\bconocimiento general\b")
_DE_ENTRADA = re.compile(r"^\W*(?:en general|por lo general|generalmente|en terminos generales)\b")  # «En general, el ozono…, pero no se mide»
_CIFRA = re.compile(r"\d[\d.,]*\d")
# Lo que explica una medición sin afirmar nada del lugar: el flujo, los gases, las unidades y de dónde sale el dato.
_DE_TODOS = """flujo cuanto gas entra sale salio suelo tierra aire hacia metro cuadrado segundo hora tiempo micromoles nanomoles gramos
    toneladas hectarea carbono dioxido metano oxido nitroso efecto invernadero mide miden medidas mediciones medicion unidad unidades
    numeros valor valores dato datos registro registros registrada reciente actual lugar sitio sitios vereda municipio departamento
    proyecto plataforma colflux wiki pagina fuente documentos diccionario lista testimonio persona"""
_VACIAS = frozenset("""sobre entre desde hasta donde cuando porque aunque tambien ademas mientras segun para como esta este estos
    estas esos esas ellos ellas puede pueden podria deben tiene tienen hacer hacen sido siendo cada todos todas mucho muchos otras
    otros mismo misma dentro fuera antes despues ahora solo segun parte forma manera ejemplo general significa indica""".split())


class SoloDeLasFuentes(PasoSalida):
    def __init__(self, respaldo_minimo: float) -> None:
        self._minimo = respaldo_minimo

    def pedir_de_nuevo(self, turno: Turno, respuesta: str) -> str | None:
        # «Esta información es conocimiento general»: lo dice él mismo, aunque las palabras coincidan.
        sueltas = self._sin_respaldo(turno, respuesta) or [
            f for f in _frases(respuesta) if turno.temas and _LO_ADMITE.search(plano(f))]
        return INDICACION.format(frases="\n".join(f"- «{f}»" for f in sueltas)) if sueltas else None

    def aplicar(self, turno: Turno, respuesta: str) -> str:
        sueltas = set(self._sin_respaldo(turno, respuesta))
        if not sueltas:
            return respuesta
        limpia = quitar_frases(respuesta, lambda f: f.strip() in sueltas)
        if len(limpia.split()) >= _CASI_VACIA:
            return limpia
        return f"{NO_ESTA} {limpia}".strip()

    def _sin_respaldo(self, turno: Turno, respuesta: str) -> list[str]:
        if not turno.temas or "carga" in turno.temas:  # un saludo, un «?» o el registro de una medición
            return []
        consultado = _lo_que_tiene(turno)
        fuente = _raices(consultado) | _raices(_DE_TODOS)
        cifras = _cifras(consultado)
        return [f for f in _frases(respuesta) if respaldo(f, fuente) < self._exigido(f) and (_DE_ENTRADA.search(plano(f)) or not (_no_afirma(f) or _con_sus_cifras(f, cifras)))]

    def _exigido(self, frase: str) -> float:
        """«En general…» anuncia que sale de memoria: se le pide más."""
        return min(1.0, self._minimo + 0.2) if _GENERAL.search(plano(frase)) else self._minimo


def respaldo(frase: str, fuente: set[str]) -> float:
    """Qué parte de las palabras con contenido de la frase está en la fuente. 1 si son muy pocas para juzgar."""
    suyas = _raices(frase)
    return len(suyas & fuente) / len(suyas) if len(suyas) >= _MIN_PALABRAS else 1.0


def _frases(respuesta: str) -> list[str]:
    return [f.strip() for linea in respuesta.splitlines() for f in re.split(r"(?<=[.?!])\s+", linea) if f.strip()]


def _no_afirma(frase: str) -> bool:
    llana = plano(frase)
    return frase.endswith("?") or bool(_NO_SABE.search(llana) or _OFRECE.search(llana))


def _cifras(texto: str) -> set[str]:
    """«2.067» y «2067», o «4,25» y «4.25», son la misma: se comparan sus dígitos."""
    return {re.sub(r"\D", "", c) for c in _CIFRA.findall(texto)}


def _con_sus_cifras(frase: str, cifras: set[str]) -> bool:
    suyas = _cifras(frase)
    return bool(suyas) and suyas <= cifras


def _raices(texto: str) -> set[str]:
    return {p[:_RAIZ] for p in re.findall(r"[a-zñ]{4,}", plano(texto)) if p not in _VACIAS}


def _lo_que_tiene(turno: Turno) -> str:
    """Los resultados de las herramientas, lo conversado y la pregunta."""
    consultado = [json.dumps(m.tool_result, ensure_ascii=False, default=str) for m in turno.mensajes if m.role == "tool"]
    # «\\nLeticia» se leería «nLeticia»: json escribe así los saltos de línea.
    return "\n".join([*consultado, *(m.text or "" for m in turno.historial), turno.texto]).replace("\\n", "\n")
