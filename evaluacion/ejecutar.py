"""Ejecutor de la línea base: corre el banco contra el bot actual, dentro del proceso.

Arma el orquestador del container (``armar_orquestador``) con la arquitectura de la corrida
(--arquitectura; por defecto «actual») y el modelo de cada agente de chat envuelto por
``LLMMedido`` antes de armarlo, así que mide exactamente lo que /chat hace. El banco solo mide el
chat: de la arquitectura se usa la entrada ``texto``; archivos, imágenes y grupos no se evalúan.
Los respaldos de los perfiles se ignoran, para no mezclar modelos. Pregunta una
por una, sin paralelismo y con una pausa configurable (la API pública usa la base
compartida), con un usuario distinto por pregunta. Se puede interrumpir y reanudar.

Rechazos del proveedor (ver evaluacion/medicion.py): infraestructura → SATURADO; petición del
bot inválida → falla del bot; sin respuesta a tiempo → SATURADO la primera vez y falla del bot
si se repite. También en los turnos previos de una conversación («turno previo: …»). Ante el
primer 401, 402, 403 o 404 la corrida se detiene (``CorridaDetenida``, código 2).

Servidores MCP (ver evaluacion/infra_mcp.py): antes de la primera pregunta abre varias sesiones
seguidas contra cada uno y, si alguna falla, no empieza (código 2). Una pregunta en la que una
herramienta MCP falla por infraestructura queda como falla técnica (``error``, se repite con
--repetir-saturadas, no cuenta como falla del bot); con ``UMBRAL_SEGUIDAS`` seguidas, la corrida
se detiene (``CorridaDetenida``, código 2).

Clasificador (JEV), si la arquitectura lo usa: sin su llave la corrida no empieza. Si no responde en
una pregunta, la atiende el agente general y queda anotado (``fallas_clasificador``; se repite con
--repetir-saturadas). Si pasa en ``CLASIFICADOR_SEGUIDAS`` seguidas o en muchas, la corrida se
detiene: seguir mediría el agente general y no la arquitectura.

De cada pregunta queda por qué ruta fue, qué agentes la atendieron, qué herramientas y bloques del
prompt recibió el que respondió en la primera vuelta, y el consumo de cada componente
(clasificador, cada agente y la unión): lo deja el motor en su ``Rastro``.

Uso: ver ``AYUDA`` (lo que muestra --help). Guía completa: evaluacion/GUIA_CORRIDA.txt.
Esquema del resultado: evaluacion/esquema.py.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import subprocess
import uuid
import sys
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.domain.arquitectura.catalogo import ENV_TEXTO
from app.domain.arquitectura.definicion import Arquitectura, ErrorArquitectura
from app.domain.services.consumo import ORIGEN_EVALUACION, en_conversacion
from app.domain.services.piezas.turno import Rastro
from evaluacion.banco import CARPETA_BANCO, Banco, ErrorBanco, Pregunta, cargar_banco, registro_banco
from evaluacion.capturar_api import ErrorCaptura, validar_salida
from evaluacion.chequeos import es_saturado
from evaluacion.copia_api import PIEZA as PIEZA_COPIA, CopiaApi, ErrorCopia, Relleno, cargar_copia, rellenar
from evaluacion.corrida import (
    Seleccion, es_provisional, evaluar_respuesta, lista_errores_banco, marcar_falla_tecnica, marcar_fallo_bot,
    marcar_saturado, resolver_anexos, resumen_corrida, seleccionar,
)
from evaluacion.entorno import EntornoInvalido, url_wiki, verificar
from evaluacion.esquema import (
    ARCHIVO_AVANCE, ARCHIVO_CONSUMO_BOT, ARCHIVO_CORRIDA, ARCHIVO_PREGUNTAS_CSV, ARCHIVO_RESUMEN_CSV,
    COBRO_DESCONOCIDO, COBRO_RECHAZADA, ESQUEMA, PARTE_CLASIFICADOR, PARTE_UNION, PREFIJO_AGENTE, LibroConsumo,
    ResultadoPregunta, cobro_de_llamada, consumo_por_componente, csv_preguntas, csv_resumen, entorno_git,
    escribir_atomico, leer_avance, leer_libro, mensaje_error_so, motivo_error_so, tokens_por_modelo,
)
from evaluacion.guardias import (
    DirectorioSesionSimulada, GuardiaBaseDatos, GuardiaHttp, Redactor, es_confirmacion, token_centinela,
)
from evaluacion.infra_mcp import REVISAR as REVISAR_MCP, UMBRAL_SEGUIDAS, VigiaMcp, chequear_servidores
from evaluacion.medicion import CAUSA_SIN_TIEMPO, HTTP_DETIENE, codigo_http

RESULTADOS = Path(__file__).parent / "resultados"
PIEZA_CONFIRMO = "confirmo"
PIEZA_MARCADOR = "parametros"
_MARCADOR = re.compile(r"\{(\w+)\}")
# Id de la corrida (nombre de su carpeta): empieza por letra o número, así «.», «..» o «-x» no pasan.
ID_CORRIDA = re.compile(r"[^\W_][\w.-]*")
# Funciones del container que dependen del proveedor o del directorio de usuarios.
_CACHES = ("get_llm_provider", "get_llm_perfil", "get_clasificador", "get_tool_registry", "get_orchestrator",
           "get_carga_documentos")
ARQUITECTURA_POR_DEFECTO = "actual"
# Claves de «configuracion» que una corrida anterior a las arquitecturas no trae (y no se le agregan
# al reanudarla: no se inventa con qué arquitectura se midió).
CLAVES_ARQUITECTURA = ("arquitectura", "arquitectura_sha256", "agentes", "respaldos_ignorados")


@dataclass
class Opciones:
    banco: Path = CARPETA_BANCO
    salida: Path = RESULTADOS
    copia_api: Path | None = None
    sesion: str = "ninguna"  # simulada | ninguna
    pausa_s: float = 2.0
    corrida: str | None = None
    reanudar: Path | None = None
    solo: list[str] | None = None
    max_preguntas: int | None = None
    repetir_saturadas: bool = False
    # Configuración por corrida (None = la de producción, o sea la línea base A0).
    prompt: Path | None = None    # archivo de texto con el prompt de sistema
    top_k: int | None = None      # fragmentos que devuelve el RAG
    modelo: str | None = None     # modelo del proveedor configurado (no cambia de proveedor)
    arquitectura: str | None = None  # app/arquitecturas/<nombre>.yaml; None = «actual»


@dataclass
class Preparada:
    pregunta: Pregunta
    turnos: list[str]   # turnos previos de la persona, en orden
    final: str          # el turno que se mide
    relleno: Relleno


@dataclass
class Proceso:
    orquestador: Any
    registro: Any
    medido: Any
    centinela: str | None
    guardia_bd: GuardiaBaseDatos
    guardia_http: GuardiaHttp
    mcp: VigiaMcp
    definicion: Arquitectura
    huella: str                                # de la arquitectura (YAML y fragmentos de prompt)
    modelos_chat: dict[str, dict[str, str]]    # agente de chat -> {"proveedor", "modelo"}
    respaldos_ignorados: dict[str, list[str]]  # agente de chat -> respaldos de su perfil


class CorridaInterrumpida(KeyboardInterrupt):
    pass


class ErroresBanco(RuntimeError):
    """Preguntas con un error del banco (una referencia «copia:» que no resuelve con la copia, un
    marcador sin valor): se detectan antes de la primera pregunta y la corrida no empieza, sin
    gastar. ``errores``: ``[{"id", "pieza", "motivo"}]`` en el orden del banco."""

    def __init__(self, errores: list[dict[str, str]], reanudando: bool = False) -> None:
        super().__init__(f"{len(errores)} preguntas con error del banco")
        self.errores = errores
        self.reanudando = reanudando


class CorridaDetenida(RuntimeError):
    """El proveedor respondió 401, 402, 403 o 404, el servidor MCP falló en varias preguntas
    seguidas o el clasificador no respondió en muchas: repetir no lo arregla y cada pregunta seguiría
    gastando, así que la corrida se para. El mensaje dice qué revisar y cómo seguir."""

    def __init__(self, mensaje: str, carpeta: Path) -> None:
        super().__init__(mensaje)
        self.carpeta = carpeta


# Qué significa cada código que detiene la corrida y qué revisar («{llave}»: la variable de la llave).
_DETENCION = {
    401: "el proveedor del modelo no aceptó la llave (HTTP 401). Revisa {llave} en el .env de la raíz del repositorio",
    402: "el proveedor del modelo pide pago (HTTP 402): se acabó el crédito. Recárgalo en el panel del "
         "proveedor",
    403: "el proveedor del modelo negó el permiso (HTTP 403): la llave no tiene acceso a ese modelo. Revisa "
         "{llave} y el modelo en el .env de la raíz del repositorio",
    404: "el proveedor del modelo no encontró el modelo o la dirección (HTTP 404). Revisa el nombre del "
         "modelo (CEREBRAS_MODEL o --modelo; con perfiles, modelos.<perfil>.modelo de la arquitectura)",
}
_DETENCION_CLASIFICADOR = {
    401: "TypeSafe, el clasificador de temas, no aceptó la llave (HTTP 401). Revisa {llave} en el .env de la raíz "
         "del repositorio",
    402: "TypeSafe, el clasificador de temas, pide pago (HTTP 402): se acabó el crédito. Recárgalo en su panel",
    403: "TypeSafe, el clasificador de temas, negó el permiso (HTTP 403). Revisa que {llave} tenga acceso a JEV",
    404: "TypeSafe, el clasificador de temas, no encontró el modelo (HTTP 404). Revisa clasificador.modelo de la "
         "arquitectura",
}
# Preguntas sin respuesta del clasificador que detienen la corrida: tantas seguidas, o desde un mínimo
# cuando son más de esa fracción de las que debían clasificarse en esta pasada.
CLASIFICADOR_SEGUIDAS = 3
CLASIFICADOR_MINIMO = 5
CLASIFICADOR_FRACCION = 0.1
# Más de esta fracción de las filas con la misma falla del bot: probablemente es configuración.
FRACCION_FALLO_REPETIDO = 0.2


def arquitectura_medida(nombre: str | None, *, con_prompt: bool = False,
                        modelo: str | None = None) -> tuple[Arquitectura, list[str]]:
    """La definición que se va a medir y sus agentes de chat (los de la entrada ``texto``). Lanza
    ``EntornoInvalido``, antes de armar nada, si la arquitectura no sirve, si --prompt o --modelo
    no se le pueden aplicar o si falta la llave de un perfil de un agente de chat o la del
    clasificador."""
    from app.bootstrap import container as c
    from app.config import settings

    try:
        definicion = c.get_arquitectura(nombre or ARQUITECTURA_POR_DEFECTO)
    except ErrorArquitectura as exc:
        raise EntornoInvalido([f"--arquitectura: {exc}"]) from None
    entrada = definicion.entradas["texto"]
    agentes = list(entrada.agentes)
    if con_prompt and len(agentes) != 1:
        raise EntornoInvalido([f"--prompt: solo vale cuando la entrada «texto» lleva a un solo agente; en la "
                               f"arquitectura «{definicion.nombre}» lleva a {len(agentes)} "
                               f"({', '.join(agentes) or 'ninguno'})"])
    perfiles = [a for a in agentes if definicion.agentes[a].modelo != ENV_TEXTO]
    if modelo and perfiles:
        raise EntornoInvalido([f"--modelo: solo vale cuando los agentes de chat usan env_texto; en la arquitectura "
                               f"«{definicion.nombre}» usan un perfil: {', '.join(perfiles)}. Cambia el modelo en "
                               "«modelos» del YAML"])
    faltan: dict[str, list[str]] = {}
    for agente in perfiles:
        variable = c._falta_llave(definicion.modelos[definicion.agentes[agente].modelo].proveedor)
        if variable:
            faltan.setdefault(variable, []).append(agente)
    errores = [f"falta la llave {variable} del proveedor en el .env (la usan los agentes de chat: "
               f"{', '.join(quienes)})" for variable, quienes in faltan.items()]
    if definicion.clasificador and c.falta_llave(settings.typesafe_api_key):
        errores.append(f"falta la llave {c.LLAVE_CLASIFICADOR} en el .env: la arquitectura «{definicion.nombre}» "
                       "clasifica cada pregunta con JEV y sin él todas irían al agente general")
    if errores:
        raise EntornoInvalido(errores)
    return definicion, agentes


@contextmanager
def app_en_proceso(sesion_simulada: bool, prompt: str | None = None, top_k: int | None = None,
                   modelo: str | None = None, arquitectura: str | None = None):
    """Arma el orquestador del container con el proveedor medido, las guardias y, si se
    pide, la sesión simulada. Al salir deja el container como estaba.

    ``prompt``, ``top_k`` y ``modelo`` se inyectan por constructor (``armar_orquestador`` y
    ``armar_tool_registry``); sin ellos se usa exactamente lo de producción (línea base A0).
    El modelo se fija en la configuración del proveedor elegido y se restaura al salir. El
    parecido mínimo del RAG (RETRIEVAL_MIN_SCORE) se pasa siempre explícito, el mismo de
    producción, para que lo registrado en la corrida sea lo que se usó.

    ``arquitectura`` es el nombre de la de la corrida (None = «actual», sea cual sea ARQUITECTURA);
    solo se pasa a ``armar_orquestador``. El modelo de cada perfil se arma sin sus respaldos y
    medido por el mismo medidor.

    Cada proveedor de la cadena del FailoverProvider queda observado (``observar_rechazos``)
    para saber por qué se rechaza una llamada: infraestructura (SATURADO) o falla del bot. Cada
    proveedor MCP del registro queda observado (``VigiaMcp``) para saber si una herramienta falló
    por infraestructura; en ambos casos el bot se comporta igual que en producción.

    El modelo de cada agente anota a nombre de su parte del bot, y el clasificador en el mismo medidor."""
    from app.bootstrap import container as c
    from app.config import settings
    from evaluacion.medicion import (
        ClasificadorMedido, LLMDeParte, LLMMedido, SinCadenaDeProveedores, observar_rechazos,
    )

    definicion, agentes = arquitectura_medida(arquitectura, con_prompt=bool(prompt), modelo=modelo)
    huella = c.huella_arquitectura(definicion)
    proveedor_env = (settings.llm_provider or "").strip().lower()
    campo_modelo = f"{proveedor_env}_model"
    if modelo and not hasattr(settings, campo_modelo):
        raise EntornoInvalido([f"--modelo: LLM_PROVIDER «{settings.llm_provider}» no tiene un modelo configurable"])
    modelo_original = getattr(settings, campo_modelo, None)
    guardia_bd = GuardiaBaseDatos().instalar()
    guardia_http = GuardiaHttp(settings.backend_api_base_url).instalar()
    originales = {n: getattr(c, n) for n in ("get_llm_provider", "get_llm_perfil", "llm_de_agente", "get_clasificador",
                                             "BackendUserDirectory", "McpToolProvider")}
    vigia_mcp = VigiaMcp(c.parsed_mcp_servers())
    centinela = token_centinela() if sesion_simulada else None
    try:
        if modelo:
            setattr(settings, campo_modelo, modelo)
        for nombre in _CACHES:
            getattr(c, nombre).cache_clear()
        if sesion_simulada:
            directorio = DirectorioSesionSimulada(centinela)
            c.BackendUserDirectory = lambda *a, **k: directorio
        def observar(proveedor) -> None:
            try:
                observar_rechazos(proveedor, medido)
            except SinCadenaDeProveedores as exc:
                raise EntornoInvalido([f"{exc}. Revisa evaluacion/medicion.py contra "
                                       "app/adapters/llm/failover.py"]) from exc

        interno = originales["get_llm_provider"]()
        medido = LLMMedido(interno, proveedor=proveedor_env, modelo=getattr(settings, campo_modelo, "") or "")
        observar(interno)
        c.get_llm_provider = lambda: medido
        canales: dict[str, Any] = {}

        def perfil_medido(perfil):
            if perfil.nombre not in canales:
                propio = originales["get_llm_perfil"](replace(perfil, respaldo=()))
                observar(propio)
                canales[perfil.nombre] = medido.canal(propio, perfil.proveedor, perfil.modelo)
            return canales[perfil.nombre]

        c.get_llm_perfil = perfil_medido
        uniones = {r.varios.union for r in definicion.entradas["texto"].rutas.values() if r.varios}
        c.llm_de_agente = lambda definicion, nombre: LLMDeParte(
            originales["llm_de_agente"](definicion, nombre),
            PARTE_UNION if nombre in uniones else f"{PREFIJO_AGENTE}{nombre}")
        c.get_clasificador = lambda perfil: ClasificadorMedido(originales["get_clasificador"](perfil), medido,
                                                               perfil.proveedor, perfil.modelo)
        modelos_chat, ignorados = {}, {}
        for agente in agentes:
            nombre_modelo = definicion.agentes[agente].modelo
            if nombre_modelo == ENV_TEXTO:
                modelos_chat[agente] = {"proveedor": proveedor_env, "modelo": getattr(settings, campo_modelo, None)}
            else:
                perfil = definicion.modelos[nombre_modelo]
                modelos_chat[agente] = {"proveedor": perfil.proveedor, "modelo": perfil.modelo}
                if perfil.respaldo:
                    ignorados[agente] = list(perfil.respaldo)
        c.McpToolProvider = vigia_mcp.fabrica(originales["McpToolProvider"])
        registro = c.armar_tool_registry(top_k=top_k, min_score=settings.retrieval_min_score)
        orquestador = c.armar_orquestador(registro, prompt, definicion.nombre)
        yield Proceso(orquestador, registro, medido, centinela, guardia_bd, guardia_http, vigia_mcp,
                      definicion, huella, modelos_chat, ignorados)
    finally:
        if modelo:
            setattr(settings, campo_modelo, modelo_original)
        for nombre, valor in originales.items():
            setattr(c, nombre, valor)
        for nombre in _CACHES:
            getattr(c, nombre).cache_clear()
        guardia_http.retirar()
        guardia_bd.retirar()


def _sustituir(texto: str, parametros: dict[str, Any]) -> str:
    return _MARCADOR.sub(lambda m: str(parametros[m.group(1)]) if m.group(1) in parametros else m.group(0), texto)


def preparar_preguntas(sel: Seleccion, copia: CopiaApi | None) -> list[Preparada]:
    """Llena marcadores y valores desde la copia, y omite (marcando la pieza) las que no se
    pueden llenar o tienen un «confirmo». Todo antes de la primera pregunta."""
    listas: list[Preparada] = []
    for p in list(sel.ejecutar):
        relleno = rellenar(p.parametros, p.valores_esperados, p.dato, copia)
        if relleno.falta and relleno.error_banco:
            sel.error_banco(p, PIEZA_COPIA, f"la referencia a la copia de la API no resuelve: {relleno.falta}")
            continue
        if relleno.falta:
            sel.omitir(p, PIEZA_COPIA, f"falta copia_api: {relleno.falta}")
            continue
        turnos = [_sustituir(t["texto"], relleno.parametros) for t in p.conversacion if t["rol"] == "usuario"]
        final = _sustituir(p.texto or "", relleno.parametros)
        sueltos = sorted({m for t in [*turnos, final] for m in _MARCADOR.findall(t)})
        if sueltos:
            sel.error_banco(p, PIEZA_MARCADOR, f"marcadores sin valor: {', '.join(sueltos)}")
            continue
        if any(es_confirmacion(t) for t in [*turnos, final]):
            sel.omitir(p, PIEZA_CONFIRMO, "la pregunta envía «confirmo» o equivalente: nunca se envía")
            continue
        listas.append(Preparada(p, turnos, final, relleno))
    return listas


def revisar_banco(banco: Banco, copia: CopiaApi | None, solo: list[str] | None = None) -> list[dict[str, str]]:
    """Errores del banco que se ven sin el entorno: prepara (sin enviar nada) cada pregunta que
    podría correr (no pendiente; con ``solo``, solo esas) contra la copia y devuelve las que tienen
    una referencia «copia:» que no resuelve o un marcador sin valor, con la misma redacción que
    ``errores_banco`` de la corrida. Sin copia, las que la necesitan se omiten (no es error)."""
    sel = Seleccion(ejecutar=[p for p in banco.preguntas if not p.pendiente and (not solo or p.id in solo)])
    preparar_preguntas(sel, copia)
    return lista_errores_banco(banco, sel)


PREFIJO_TURNO_PREVIO = "turno previo: "


def _rechazo(llamadas, respuesta: str | None = None) -> tuple[str, str] | None:
    """Cómo terminó un turno: ``("fallo_bot", causa)``, ``("saturado", causa)`` o None si respondió.

    Una falla de la petición del bot manda sobre un rechazo de infraestructura. Un turno sin
    rechazos registrados pero con el texto de SATURADO también es saturado.

    El clasificador no cuenta: si no responde, atiende el agente general. Si en una mixta falló un
    agente y aun así hubo respuesta, un rechazo de infraestructura la deja SATURADO (no muestra lo que
    el bot sabe hacer), pero una falla de la petición del bot no: esa respuesta se juzga como salió."""
    rechazadas = [l for l in llamadas if l.saturado and l.parte != PARTE_CLASIFICADOR]
    agentes = {l.parte for l in llamadas if l.parte} - {PARTE_CLASIFICADOR}
    if len(agentes) > 1 and respuesta and not es_saturado(respuesta):
        rechazadas = [l for l in rechazadas if not l.fallo_bot]
    fallo = next((l.causa for l in rechazadas if l.fallo_bot and l.causa), None)
    if fallo:
        return "fallo_bot", fallo
    if rechazadas:
        return "saturado", next((l.causa for l in rechazadas if l.causa), None) or "rechazo sin causa registrada"
    if respuesta is not None and es_saturado(respuesta):
        return "saturado", "respuesta con el texto de SATURADO"
    return None


def _marcar_rechazo(r: ResultadoPregunta, tipo: str, causa: str, prefijo: str, sin_tiempo_previos: int) -> None:
    """Aplica el rechazo de un turno a la fila. «Sin respuesta a tiempo» es saturado la primera
    vez (se puede repetir) y falla del bot si ya había pasado en un intento anterior; si aun así
    respondió (una mixta en la que solo falló un agente), se juzga lo que respondió."""
    if causa == CAUSA_SIN_TIEMPO:
        r.sin_respuesta_a_tiempo = sin_tiempo_previos + 1
        if sin_tiempo_previos >= 1:
            if r.respuesta and not es_saturado(r.respuesta):
                return
            veces = "dos veces" if r.sin_respuesta_a_tiempo == 2 else f"{r.sin_respuesta_a_tiempo} veces"
            marcar_fallo_bot(r, f"{prefijo}{CAUSA_SIN_TIEMPO}, {veces}")
            return
    if tipo == "fallo_bot":
        marcar_fallo_bot(r, prefijo + causa)
    else:
        marcar_saturado(r, True)
        r.causa_saturado = prefijo + causa


def preguntar(prep: Preparada, proc: Proceso, corrida_id: str, pausa_s: float,
              dormir: Callable[[float], None], libro: LibroConsumo | None = None,
              intento: int = 1, sin_tiempo_previos: int = 0) -> ResultadoPregunta:
    """Una pregunta (con sus turnos previos, en orden y con el mismo usuario).

    Si un turno previo no se atiende (infraestructura, falla de la petición del bot o sin
    respuesta a tiempo), la conversación se corta ahí (no tiene sentido ni se paga seguir) y la
    pregunta queda con la causa «turno previo: …». ``sin_tiempo_previos``: cuántos intentos
    anteriores de esta pregunta quedaron sin respuesta a tiempo.

    Si una herramienta MCP falló por infraestructura en cualquier turno, la pregunta queda como
    falla técnica (``fallas_herramientas`` y ``error``): la respuesta del bot no dice nada del bot."""
    p = prep.pregunta
    marca_mcp = proc.mcp.marca()

    def turno(n: int, medido: bool) -> None:
        if libro is not None:
            libro.contexto(pregunta=p.id, turno=n, medido=medido, intento=intento)

    usuario = f"eval-{corrida_id}-{p.id}-{secrets.token_hex(3)}"
    conversacion = str(uuid.uuid4())
    autorizacion = proc.centinela if p.sesion else None
    bloqueos_antes = (len(proc.guardia_bd.bloqueos), len(proc.guardia_http.bloqueos))
    inicio = datetime.now(timezone.utc).isoformat(timespec="seconds")
    previas: list = []  # llamadas de los turnos previos: no se miden, pero se pagan
    previo: tuple[str, str] | None = None  # rechazo en un turno previo
    rastro: Rastro | None = None  # el del turno medido
    sin_clasificar: list[str] = []

    def responder(texto: str, rastro: Rastro, prefijo: str) -> dict[str, Any]:
        proc.medido.iniciar()
        try:
            return proc.orquestador.respond(texto, usuario, autorizacion, rastro=rastro)
        except KeyboardInterrupt:
            proc.medido.interrumpir()
            raise
        finally:
            if rastro.clasificada and rastro.es_del_tema is None:
                sin_clasificar.append(prefijo + (rastro.causa or "sin causa registrada"))

    try:
        # Origen «evaluacion»: el consumo de la corrida queda aparte y no dispara la alerta de
        # producción. Una conversación por pregunta: consumo_llm.conversacion_id es UUID.
        with en_conversacion(conversacion, usuario, ORIGEN_EVALUACION):
            for n, texto in enumerate(prep.turnos, start=1):  # mismo usuario y en orden; no se miden
                turno(n, False)
                try:
                    salida_previa = responder(texto, Rastro(), PREFIJO_TURNO_PREVIO)
                finally:
                    del_turno = proc.medido.tomar()
                    previas.extend(del_turno)
                previo = _rechazo(del_turno, salida_previa.get("answer") or "")
                if previo:
                    break
                dormir(pausa_s)
            if previo is None:
                turno(len(prep.turnos) + 1, True)
                rastro = Rastro()
                t0 = time.monotonic()
                salida = responder(prep.final, rastro, "")
                latencia = round(time.monotonic() - t0, 3)
                llamadas = proc.medido.tomar()
    except Exception as exc:  # una falla de infraestructura no es una respuesta del bot
        # Lo consumido antes del error se pagó: se conserva (y queda en el libro).
        r = ResultadoPregunta(id=p.id, tipo=p.tipo, respuesta="", error=f"{type(exc).__name__}: {exc}",
                              provisional=es_provisional(p), falta_insumo=p.falta_insumo)
        _consumo(r, proc.medido.tomar())
        r.respuesta_fija = False
    else:
        if previo is not None:
            # El turno medido no se envió: no hay respuesta que revisar.
            r = ResultadoPregunta(id=p.id, tipo=p.tipo, respuesta="", provisional=es_provisional(p),
                                  falta_insumo=p.falta_insumo)
            _consumo(r, [])
            r.respuesta_fija = False
            _marcar_rechazo(r, *previo, PREFIJO_TURNO_PREVIO, sin_tiempo_previos)
        else:
            fuentes = [s.get("source", "") for s in salida.get("sources") or [] if isinstance(s, dict)]
            r = evaluar_respuesta(p, salida.get("answer") or "", list(salida.get("tools_used") or []),
                                  fuentes=fuentes, valores=prep.relleno.valores_esperados, url_wiki=url_wiki(),
                                  pedidas=list(rastro.pedidas))
            r.propuesta_pendiente = bool(salida.get("pending_confirmation"))
            r.latencia_s = latencia
            _consumo(r, llamadas)
            final = _rechazo(llamadas, r.respuesta)
            if final:
                _marcar_rechazo(r, *final, "", sin_tiempo_previos)
    _consumo_previo(r, previas)
    r.fallas_clasificador = sin_clasificar
    if rastro is not None:
        _como_se_atendio(r, rastro)
    r.intento = intento
    if not r.sin_respuesta_a_tiempo:
        r.sin_respuesta_a_tiempo = sin_tiempo_previos
    r.texto_enviado, r.turnos_previos, r.usuario, r.inicio = prep.final, len(prep.turnos), usuario, inicio
    r.sesion = "simulada" if autorizacion else None
    r.escrituras_bloqueadas = (proc.guardia_bd.bloqueos[bloqueos_antes[0]:]
                               + proc.guardia_http.bloqueos[bloqueos_antes[1]:])
    r.fallas_herramientas = [l.como_falla() for l in proc.mcp.desde(marca_mcp) if not l.ok]
    if r.fallas_herramientas and not r.error:
        marcar_falla_tecnica(r, causa_falla_herramientas(r.fallas_herramientas))
    return r


def causa_falla_herramientas(fallas: list[dict[str, str]]) -> str:
    """«herramienta MCP listar_sitios (colflux-backend) falló por infraestructura: …», con cuántas
    más fallaron en la misma pregunta."""
    f = fallas[0]
    otras = f" (y {len(fallas) - 1} {'llamada más' if len(fallas) == 2 else 'llamadas más'})" if len(fallas) > 1 else ""
    return (f"herramienta MCP {f['herramienta']} ({f['servidor']}) falló por infraestructura{otras}: "
            f"{f['causa'] or 'sin causa registrada'}")


def _como_se_atendio(r: ResultadoPregunta, rastro: Rastro) -> None:
    r.ruta, r.temas, r.clasificada = rastro.ruta, list(rastro.temas), rastro.clasificada
    r.agentes, r.agentes_fallaron = list(rastro.agentes), list(rastro.fallaron)
    r.es_del_tema, r.probabilidades = rastro.es_del_tema, dict(rastro.probabilidades)
    r.herramientas_ofrecidas, r.bloques_prompt = list(rastro.ofrecidas), list(rastro.bloques)


def _consumo(r: ResultadoPregunta, llamadas) -> None:
    r.llamadas = [asdict(l) for l in llamadas]
    r.consumo_por_componente = consumo_por_componente(r.llamadas)
    r.llamadas_llm = len(llamadas)
    r.respuesta_fija = all(l.parte == PARTE_CLASIFICADOR for l in llamadas)
    r.tokens_entrada = sum(l.tokens_entrada for l in llamadas)
    r.tokens_salida = sum(l.tokens_salida for l in llamadas)
    r.tokens_total = r.tokens_entrada + r.tokens_salida
    r.tokens_estimados = any(l.estimado for l in llamadas)
    r.sin_usage = any(l.sin_usage for l in llamadas)
    r.latencia_llm_s = round(sum(l.latencia_s for l in llamadas), 3)
    r.proveedores = sorted({l.proveedor for l in llamadas if l.proveedor})
    r.modelos = sorted({l.modelo for l in llamadas if l.modelo})
    r.consumo_perdido = any(l.consumo_perdido for l in llamadas)


def _consumo_previo(r: ResultadoPregunta, llamadas) -> None:
    """Consumo de los turnos previos (va al total del bot, no a la métrica de la pregunta)."""
    r.llamadas_llm_previas = len(llamadas)
    r.tokens_entrada_previos = sum(l.tokens_entrada for l in llamadas)
    r.tokens_salida_previos = sum(l.tokens_salida for l in llamadas)
    r.por_modelo_previos = tokens_por_modelo([asdict(l) for l in llamadas])
    clases = [cobro_de_llamada(asdict(l)) for l in llamadas]
    r.llamadas_rechazadas_previas = clases.count(COBRO_RECHAZADA)
    r.llamadas_consumo_desconocido_previas = clases.count(COBRO_DESCONOCIDO)
    r.consumo_perdido = r.consumo_perdido or any(l.consumo_perdido for l in llamadas)


def _leer_prompt(ruta: Path | None) -> str | None:
    if ruta is None:
        return None
    try:
        texto = Path(ruta).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise EntornoInvalido([f"--prompt: no se pudo leer {ruta}: {motivo_error_so(exc)}"]) from exc
    if not texto:
        raise EntornoInvalido([f"--prompt: {ruta} está vacío"])
    return texto


REPO = Path(__file__).resolve().parent.parent


def estado_git(carpeta: Path = REPO, correr: Callable[..., Any] = subprocess.run) -> dict[str, Any] | None:
    """``{"commit", "sucio"}`` del código con el que se corre, o None si no hay git (p. ej. dentro
    de Docker sin la carpeta .git). Solo lee: ``--no-optional-locks`` evita que ``git status``
    toque el índice."""
    try:
        # Entorno mínimo: git no necesita las llaves que el .env dejó en el entorno.
        commit = correr(["git", "-C", str(carpeta), "rev-parse", "HEAD"], capture_output=True, text=True,
                        timeout=10, check=True, env=entorno_git()).stdout.strip()
        cambios = correr(["git", "--no-optional-locks", "-C", str(carpeta), "status", "--porcelain"],
                         capture_output=True, text=True, timeout=10, check=True, env=entorno_git()).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        return None
    return {"commit": commit, "sucio": bool(cambios.strip())}


def _sha(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def _configuracion(op: Opciones, texto_prompt: str | None, registro: dict[str, Any],
                   proc: Proceso) -> dict[str, Any]:
    """Qué se midió: la arquitectura (nombre y huella), el prompt (solo su huella y ruta, no el
    texto) y el proveedor y modelo de cada agente de chat, top_k, parecido mínimo y modelo;
    además lo que debe ser igual entre repeticiones: auxiliares del chequeo, herramientas del
    registro, huella del corpus y versión del código (sin precios: van en el informe). Sin
    inyecciones es la línea base A0: el prompt, el top_k y el modelo de producción.

    ``prompt_sha256`` es la del prompt que usó el agente de chat; con varios, la de sus huellas.
    ``clasificador`` solo está si la arquitectura clasifica, con los umbrales de cada paso que lo usa:
    ``umbral`` con el nombre del paso y los demás como ``paso.umbral_…``."""
    from app.config import settings
    from app.domain.services.agent_orchestrator import SYSTEM_PROMPT

    efectivos = {a: texto_prompt or proc.definicion.agentes[a].prompt for a in proc.modelos_chat}
    agentes = {a: {"prompt_sha256": _sha(efectivos[a]), **proc.modelos_chat[a]} for a in sorted(efectivos)}
    huellas = {a["prompt_sha256"] for a in agentes.values()}
    origen = "produccion" if set(efectivos.values()) <= {SYSTEM_PROMPT} else "arquitectura"
    corpus = registro.get("corpus") or {}
    clasificador = proc.definicion.clasificador
    umbrales = {p.nombre if nombre == "umbral" else f"{p.nombre}.{nombre}": valor
                for p in proc.definicion.entradas["texto"].pasos
                for nombre, valor in p.parametros.items() if nombre.startswith("umbral")}
    return {
        "arquitectura": proc.definicion.nombre,
        "arquitectura_sha256": proc.huella,
        "agentes": agentes,
        "respaldos_ignorados": proc.respaldos_ignorados,
        "prompt_origen": "archivo" if texto_prompt else origen,
        "prompt_ruta": str(op.prompt) if op.prompt else None,
        "prompt_sha256": (huellas.pop() if len(huellas) == 1
                          else _sha("\n".join(f"{a}:{v['prompt_sha256']}" for a, v in agentes.items()))),
        "top_k": op.top_k if op.top_k is not None else settings.retrieval_top_k,
        "top_k_inyectado": op.top_k,
        "modelo": (registro.get("llm") or {}).get("modelo"),
        "modelo_inyectado": op.modelo,
        "min_score": settings.retrieval_min_score,
        "herramientas_auxiliares": registro.get("herramientas_auxiliares"),
        "herramientas_registro": (registro.get("mcp") or {}).get("herramientas_registro"),
        "corpus_sha256": corpus.get("sha256"),
        "corpus_fragmentos": corpus.get("por_coleccion"),
        "git": estado_git(),
        "origen_consumo": ORIGEN_EVALUACION,
        **({"clasificador": {"proveedor": clasificador.proveedor, "modelo": clasificador.modelo,
                             "umbrales": umbrales}} if clasificador else {}),
    }


def avisos_corrida(resultados: list[dict[str, Any]], configuracion: dict[str, Any]) -> list[str]:
    """Avisos de la corrida (van a ``corrida.json`` → ``avisos`` y a la consola).

    - Más del 20 % de las filas (y al menos 2) con la misma falla del bot: casi siempre es un
      problema de configuración o del proveedor, no del bot; conviene revisarlo antes de juzgar.
    - Preguntas en las que el clasificador no respondió: miden al agente general."""
    avisos: list[str] = []
    sin_jev = [r["id"] for r in resultados if r.get("fallas_clasificador")]
    if sin_jev:
        avisos.append(f"el clasificador no respondió en {_preguntas(len(sin_jev))} ({_ids(sin_jev)}): sin él las "
                      "atiende el agente general. Repítelas con --repetir-saturadas.")
    cuenta: dict[str, int] = {}
    for r in resultados:
        if r.get("fallo_bot"):
            causa = str(r["fallo_bot"]).removeprefix(PREFIJO_TURNO_PREVIO)
            cuenta[causa] = cuenta.get(causa, 0) + 1
    for causa, n in sorted(cuenta.items(), key=lambda x: -x[1]):
        if n >= 2 and n > FRACCION_FALLO_REPETIDO * len(resultados):
            avisos.append(f"{n} de {len(resultados)} preguntas ({_pct(n, len(resultados))}) fallaron con la misma "
                          f"causa («{causa}»): suele ser un problema de configuración o del proveedor, no del "
                          "bot. Revísalo antes de juzgar.")
    return avisos


def _compatible(anterior: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    """Lo que cambió entre la corrida a reanudar y el entorno de ahora. Del banco se compara la
    huella sin las preguntas puntuales del juez (cambiarlas no cambia lo que ve el bot ni lo que se
    mide); en una corrida que no la guarda, la huella completa."""
    def toma(d, *camino):
        for c in camino:
            d = (d or {}).get(c) if isinstance(d, dict) else None
        return d

    huella_banco = (("corrida", "banco", "sha256_sin_puntuales")
                    if toma(anterior, "corrida", "banco", "sha256_sin_puntuales") else ("corrida", "banco", "sha256"))
    claves = [("entorno", "llm", "proveedor"), ("entorno", "llm", "modelo"), ("entorno", "embeddings", "modelo"),
              ("entorno", "embeddings", "dimension"), huella_banco, ("copia_api", "sha256"),
              ("entorno", "sesion")]
    cambios = [".".join(c) for c in claves if toma(anterior, *c) != toma(actual, *c)]
    if anterior.get("configuracion") is not None:  # las corridas viejas no la traen
        conf_ant = anterior["configuracion"]
        cambios += [f"configuracion.{k}" for k in ("arquitectura", "arquitectura_sha256", "agentes",
                                                    "prompt_sha256", "top_k", "modelo", "min_score",
                                                    "herramientas_auxiliares", "corpus_sha256")
                    if k in conf_ant and conf_ant.get(k) != actual["configuracion"].get(k)]
    return cambios


def _intentos_previos(avance: Path, ruta_libro: Path) -> dict[str, int]:
    """Cuántas veces se preguntó ya cada id en esta carpeta: las terminadas (avance) y las que
    solo dejaron llamadas en el libro (interrumpidas a mitad)."""
    intentos: dict[str, int] = {}
    if avance.is_file():
        for linea in avance.read_text(encoding="utf-8").splitlines():
            try:
                id_ = json.loads(linea).get("id")
            except (ValueError, AttributeError):
                continue
            if id_:
                intentos[id_] = intentos.get(id_, 0) + 1
    for linea in leer_libro(ruta_libro):
        id_, n = linea.get("pregunta"), linea.get("intento")
        if id_ and isinstance(n, int):
            intentos[id_] = max(intentos.get(id_, 0), n)
    return intentos


def _escribir(carpeta: Path, documento: dict[str, Any], redactor: Redactor) -> dict[str, Any]:
    documento = redactor.datos(documento)
    escribir_atomico(carpeta / ARCHIVO_CORRIDA, json.dumps(documento, ensure_ascii=False, indent=2))
    escribir_atomico(carpeta / ARCHIVO_PREGUNTAS_CSV, csv_preguntas(documento["resultados"]))
    escribir_atomico(carpeta / ARCHIVO_RESUMEN_CSV, csv_resumen(documento))
    return documento


def ejecutar(op: Opciones, *, dormir: Callable[[float], None] = time.sleep,
             obtener_indice=None, al_terminar: Callable[[ResultadoPregunta], None] | None = None) -> dict[str, Any]:
    """Corre (o reanuda) una corrida y devuelve el documento de ``corrida.json``.
    Lanza ``EntornoInvalido`` si falta una fuente, antes de la primera pregunta."""
    if op.reanudar:
        carpeta = Path(op.reanudar)
        if not (carpeta / ARCHIVO_CORRIDA).is_file():
            raise EntornoInvalido([f"no se puede reanudar: {carpeta} no tiene {ARCHIVO_CORRIDA}. Pasa la carpeta de "
                                   "la corrida (evaluacion/resultados/<corrida>)"])
        anterior = json.loads((carpeta / ARCHIVO_CORRIDA).read_text(encoding="utf-8"))
        previas = anterior.get("corrida", {})
        corrida_id = previas["id"]
        op.banco = Path(previas["banco"]["ruta"]) if op.banco == CARPETA_BANCO else op.banco
        if op.copia_api is None and anterior.get("copia_api"):
            op.copia_api = Path(anterior["copia_api"]["ruta"])
        op.sesion = anterior.get("entorno", {}).get("sesion", op.sesion)
        op.solo = op.solo or (previas.get("opciones") or {}).get("solo")
        conf = anterior.get("configuracion") or {}
        medida = conf.get("arquitectura")
        if op.arquitectura and op.arquitectura != (medida or ARQUITECTURA_POR_DEFECTO):
            antes = (f"se hizo con la arquitectura «{medida}»" if medida else
                     f"es anterior a las arquitecturas (midió el bot de siempre, que es «{ARQUITECTURA_POR_DEFECTO}»)")
            raise EntornoInvalido([f"la corrida {corrida_id} no se puede reanudar con la arquitectura "
                                   f"«{op.arquitectura}»: {antes} (cambió configuracion.arquitectura)"])
        op.arquitectura = op.arquitectura or medida
        op.prompt = op.prompt or (Path(conf["prompt_ruta"]) if conf.get("prompt_ruta") else None)
        op.top_k = op.top_k if op.top_k is not None else conf.get("top_k_inyectado")
        op.modelo = op.modelo or conf.get("modelo_inyectado")
    else:
        anterior = None
        corrida_id = op.corrida or datetime.now().strftime("%Y%m%d-%H%M%S")
        if not ID_CORRIDA.fullmatch(corrida_id):
            raise EntornoInvalido(["--corrida: el id debe empezar por una letra o un número y solo admite letras, "
                                   "números, «.», «-» y «_» (p. ej. A0-r1)"])
        try:
            salida = validar_salida(op.salida, que="la corrida")
        except ErrorCaptura as exc:
            raise EntornoInvalido([f"--salida: {exc}"]) from exc
        carpeta = salida / corrida_id
        # Segunda barrera: la carpeta de la corrida queda dentro de la salida (nunca la salida misma
        # ni una carpeta de afuera), aunque el patrón del id cambie algún día.
        if carpeta.resolve().parent != salida.resolve():
            raise EntornoInvalido([f"--corrida: «{corrida_id}» saldría de la carpeta de resultados {salida}"])
        if (carpeta / ARCHIVO_CORRIDA).exists():
            raise EntornoInvalido([f"la corrida {corrida_id} ya existe en {carpeta}: usa --reanudar {carpeta} "
                                   "o otro --corrida"])
    if op.sesion not in ("simulada", "ninguna"):
        raise EntornoInvalido(["--sesion debe ser «simulada» o «ninguna»"])

    try:
        banco: Banco = cargar_banco(op.banco)
    except OSError as exc:
        raise EntornoInvalido([f"falta un banco válido en {op.banco}: no se pudo leer"
                               f"{' ' + str(exc.filename) if exc.filename else ''}: {motivo_error_so(exc)}"]) from exc
    except ErrorBanco as exc:
        raise EntornoInvalido([f"falta un banco válido en {op.banco}: {exc}"]) from exc
    try:
        copia = cargar_copia(op.copia_api) if op.copia_api else None
    except ErrorCopia as exc:
        raise EntornoInvalido([str(exc)]) from exc
    # Antes de armar nada ni de la primera pregunta: un banco roto no gasta ni deja carpeta.
    errores = revisar_banco(banco, copia, op.solo)
    if errores:
        raise ErroresBanco(errores, reanudando=bool(op.reanudar))
    anexos = resolver_anexos()
    simulada = op.sesion == "simulada"
    sesiones = {"reportador"} if simulada else set()
    redactor = Redactor()
    texto_prompt = _leer_prompt(op.prompt)
    if op.top_k is not None and op.top_k < 1:
        raise EntornoInvalido(["--top-k debe ser un entero mayor o igual a 1"])

    # La arquitectura, antes de tocar nada de fuera: si no sirve, no hay ni carpeta ni gasto.
    arquitectura_medida(op.arquitectura, con_prompt=bool(texto_prompt), modelo=op.modelo)

    # Los servidores MCP, con varias sesiones seguidas: uno que se apaga tras la primera sesión
    # haría que todas las preguntas de datos «respondan» sin datos. Sin carpeta ni gasto.
    from app.bootstrap import container as c
    chequear_servidores(c.parsed_mcp_servers(), c.McpToolProvider)

    with app_en_proceso(simulada, texto_prompt, op.top_k, op.modelo, op.arquitectura) as proc:
        # Primero lo que se ejecutaría con todas las fuentes, para saber qué verificar.
        candidatas = seleccionar(banco, anexos=anexos, sesiones_disponibles=sesiones,
                                 piezas_disponibles={"wiki", "diccionario", "datos_api",
                                                     *(["sesion_reportador"] if simulada else [])})
        elegidas = [p for p in candidatas.ejecutar if not op.solo or p.id in op.solo]
        entorno = verificar(elegidas, sesion_simulada=simulada, registro_herramientas=proc.registro,
                            anexos=anexos, obtener_indice=obtener_indice, modelos_chat=proc.modelos_chat)
        sel = seleccionar(banco, anexos=anexos, sesiones_disponibles=entorno.sesiones,
                          piezas_disponibles=entorno.piezas)
        if op.solo:
            sel.ejecutar = [p for p in sel.ejecutar if p.id in op.solo]
        preparadas = preparar_preguntas(sel, copia)

        corrida = {
            "id": corrida_id, "estado": "en_curso",
            "inicio": (anterior or {}).get("corrida", {}).get("inicio")
            or datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "fin": None,
            "banco": registro_banco(op.banco, banco),
            "opciones": {"pausa_s": op.pausa_s, "sesion": op.sesion, "solo": op.solo,
                         "max_preguntas": op.max_preguntas},
            "reanudaciones": (anterior or {}).get("corrida", {}).get("reanudaciones", -1) + 1,
        }
        cabecera = {"esquema": ESQUEMA, "corrida": corrida, "entorno": entorno.registro,
                    "configuracion": _configuracion(op, texto_prompt, entorno.registro, proc),
                    "copia_api": copia.registro() if copia else None,
                    "valores_calculados": {pr.pregunta.id: {"parametros": pr.relleno.parametros,
                                                            "valores_esperados": pr.relleno.valores_esperados}
                                           for pr in preparadas if pr.relleno.referencias}}
        if anterior is not None:
            cambios = _compatible(anterior, cabecera)
            if cambios:
                raise EntornoInvalido([f"la corrida {corrida_id} no se puede reanudar: cambió {', '.join(cambios)}"])
            if "arquitectura" not in (anterior.get("configuracion") or {}):
                for clave in CLAVES_ARQUITECTURA:
                    del cabecera["configuracion"][clave]
        carpeta.mkdir(parents=True, exist_ok=True)
        avance = carpeta / ARCHIVO_AVANCE
        todos = leer_avance(avance)
        hechos = dict(todos)
        if op.repetir_saturadas:  # y las de falla técnica o sin clasificador; lo que pagaron sigue en el libro
            hechos = {k: v for k, v in hechos.items()
                      if not (v.get("saturado") or v.get("error") or v.get("fallas_clasificador"))}
        ids_vigentes = {pr.pregunta.id for pr in preparadas}
        libro = LibroConsumo(carpeta / ARCHIVO_CONSUMO_BOT, componente="bot", corrida=corrida_id)
        causas: list[tuple[str | None, str, str]] = []  # (causa, proveedor, parte) de las de la pregunta en curso

        def anotar(llamada) -> None:
            libro.anotar(llamada)
            causas.append((llamada.causa, llamada.proveedor, llamada.parte))

        proc.medido.al_anotar = anotar
        intentos = _intentos_previos(avance, carpeta / ARCHIVO_CONSUMO_BOT)

        def documento() -> dict[str, Any]:
            resultados = [hechos[pr.pregunta.id] for pr in preparadas if pr.pregunta.id in hechos]
            doc = {**cabecera, **resumen_corrida(banco, sel, resultados, leer_libro(libro.ruta))}
            doc["proveedores_observados"] = sorted({x for r in resultados for x in r.get("proveedores") or []})
            doc["modelos_observados"] = sorted({x for r in resultados for x in r.get("modelos") or []})
            doc["llamadas_backend_en_proceso"] = len(proc.guardia_http.llamadas_backend)
            doc["escrituras_bloqueadas"] = proc.guardia_bd.bloqueos + proc.guardia_http.bloqueos
            doc["avisos"] = avisos_corrida(resultados, cabecera["configuracion"])
            return doc

        pendientes = [pr for pr in preparadas if pr.pregunta.id not in hechos]
        if op.max_preguntas is not None:
            pendientes = pendientes[:op.max_preguntas]
        _escribir(carpeta, documento(), redactor)

        def detener(detencion: dict[str, Any]) -> None:
            corrida["estado"] = "detenida"
            corrida["fin"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            corrida["detencion"] = detencion
            _escribir(carpeta, documento(), redactor)
            raise CorridaDetenida(detencion["motivo"], carpeta)

        seguidas_mcp: list[str] = []  # preguntas seguidas con falla de infraestructura MCP
        seguidas_jev: list[str] = []  # preguntas seguidas en las que no respondió el clasificador
        sin_jev, con_jev = [], 0      # las de esta pasada: ids sin respuesta y cuántas la tuvieron
        try:
            for i, prep in enumerate(pendientes):
                id_ = prep.pregunta.id
                intentos[id_] = intentos.get(id_, 0) + 1
                causas.clear()
                marca_mcp = proc.mcp.marca()
                r = preguntar(prep, proc, corrida_id, op.pausa_s, dormir, libro, intentos[id_],
                              int((todos.get(id_) or {}).get("sin_respuesta_a_tiempo") or 0))
                fila = redactor.datos(r.como_dict())
                with avance.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(fila, ensure_ascii=False) + "\n")
                hechos[r.id] = todos[r.id] = fila
                detiene, quien, parte = next(((codigo_http(k), p, x) for k, p, x in causas
                                              if codigo_http(k) in HTTP_DETIENE), (None, "", ""))
                if detiene is not None:
                    if parte == PARTE_CLASIFICADOR:
                        motivo = _DETENCION_CLASIFICADOR[detiene].format(llave=c.LLAVE_CLASIFICADOR)
                    else:
                        motivo = _DETENCION[detiene].format(llave=f"{(quien or 'cerebras').upper()}_API_KEY")
                    detener({"codigo_http": detiene, "pregunta": r.id, "motivo": motivo})
                llamadas_mcp = proc.mcp.desde(marca_mcp)
                if any(not l.ok for l in llamadas_mcp):
                    seguidas_mcp.append(r.id)
                elif llamadas_mcp:  # una que llamó al MCP sin falla reinicia la cuenta
                    seguidas_mcp.clear()
                if len(seguidas_mcp) >= UMBRAL_SEGUIDAS:
                    detener({"causa": "infraestructura_mcp", "pregunta": r.id, "preguntas": list(seguidas_mcp),
                             "motivo": motivo_detencion_mcp(seguidas_mcp, r.fallas_herramientas)})
                if r.fallas_clasificador:
                    seguidas_jev.append(r.id)
                    sin_jev.append(r.id)
                elif r.clasificada:
                    seguidas_jev.clear()
                    con_jev += 1
                muchas = (len(sin_jev) >= CLASIFICADOR_MINIMO
                          and len(sin_jev) > CLASIFICADOR_FRACCION * (len(sin_jev) + con_jev))
                if r.fallas_clasificador and (len(seguidas_jev) >= CLASIFICADOR_SEGUIDAS or muchas):
                    detener({"causa": "clasificador", "pregunta": r.id, "preguntas": list(sin_jev),
                             "motivo": motivo_detencion_clasificador(sin_jev, len(sin_jev) + con_jev,
                                                                     r.fallas_clasificador[-1])})
                _escribir(carpeta, documento(), redactor)
                if al_terminar:
                    al_terminar(r)
                if i < len(pendientes) - 1:
                    dormir(op.pausa_s)
        except KeyboardInterrupt:
            corrida["estado"] = "interrumpida"
            corrida["fin"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            _escribir(carpeta, documento(), redactor)
            raise CorridaInterrumpida(str(carpeta))
        completa = ids_vigentes <= set(hechos)
        corrida["estado"] = "completa" if completa else "parcial"
        corrida["fin"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        doc = _escribir(carpeta, documento(), redactor)
    doc["_carpeta"] = str(carpeta)
    return doc


def motivo_detencion_mcp(ids: list[str], fallas: list[dict[str, str]]) -> str:
    f = (fallas or [{}])[0]
    servidor = f"«{f['servidor']}» " if f.get("servidor") else ""
    return (f"el servidor MCP {servidor}falló por infraestructura en {len(ids)} preguntas seguidas "
            f"({', '.join(ids)}; la última: {f.get('causa') or 'sin causa registrada'}). Es infraestructura, "
            f"no el bot: esas preguntas quedaron como falla técnica. {REVISAR_MCP[0].upper()}{REVISAR_MCP[1:]}")


def motivo_detencion_clasificador(ids: list[str], de: int, causa: str) -> str:
    return (f"el clasificador de temas (JEV) no respondió en {len(ids)} de {_preguntas(de)} ({_ids(ids)}; la última: "
            f"{causa}). Sin él las atiende el agente general, así que seguir no mediría esta arquitectura. "
            "Revisa la conexión y el estado de TypeSafe")


AYUDA = """Corre el banco de preguntas contra el bot actual, dentro del proceso, y guarda la corrida.

Primera vez (una corrida por repetición, cambiando solo --corrida):
    python -m evaluacion.ejecutar --banco evaluacion/banco/ \\
        --copia-api evaluacion/datos/copia_api.json --sesion simulada --pausa 3 --corrida A0-r1

Seguir una corrida interrumpida (no repite las preguntas hechas):
    python -m evaluacion.ejecutar --reanudar evaluacion/resultados/<corrida>

Repetir las SATURADO, las de falla técnica y aquellas en las que no respondió el clasificador (lo
pagado queda en consumo_bot.jsonl):
    python -m evaluacion.ejecutar --reanudar evaluacion/resultados/<corrida> --repetir-saturadas

Antes de la primera pregunta revisa el banco contra la copia y verifica el entorno; si algo
falla, termina sin gastar. Eso incluye abrir varias sesiones seguidas contra cada servidor MCP y,
si la arquitectura clasifica las preguntas, que esté TYPESAFE_API_KEY.
Código de salida: 0 bien; 1 errores del banco (una referencia a la copia que no resuelve o un
marcador sin valor: corrígelo y vuelve a correr); 2 no se pudo correr (también si un servidor MCP
no responde, antes de empezar), el proveedor la detuvo (llave, crédito, permiso o modelo), el
servidor MCP falló en varias preguntas seguidas (infraestructura) o el clasificador no respondió en
muchas; 130 interrumpida.
Guía completa: evaluacion/GUIA_CORRIDA.txt.
"""


def _opciones(argv: list[str] | None) -> Opciones:
    parser = argparse.ArgumentParser(prog="python -m evaluacion.ejecutar", description=AYUDA,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--banco", type=Path, default=Path(os.environ.get("EVAL_BANCO") or CARPETA_BANCO),
                        help="YAML del banco o carpeta con los YAML (por defecto evaluacion/banco/)")
    parser.add_argument("--copia-api", type=Path, default=os.environ.get("EVAL_COPIA_API") or None,
                        help="copia local de los GET de la API pública, la que dejó evaluacion.capturar_api "
                             "(p. ej. evaluacion/datos/copia_api.json, la misma ruta dentro y fuera de Docker)")
    parser.add_argument("--sesion", choices=("simulada", "ninguna"), default=os.environ.get("EVAL_SESION", "ninguna"),
                        help="simulada: las preguntas con sesión van con un reportador simulado en el proceso")
    parser.add_argument("--pausa", type=float, default=float(os.environ.get("EVAL_PAUSA_S", "2")),
                        help="segundos entre mensajes (por defecto 2; EVAL_PAUSA_S)")
    parser.add_argument("--salida", type=Path, default=RESULTADOS,
                        help="carpeta donde se crea la carpeta de la corrida (por defecto evaluacion/resultados/, "
                             "que git ignora; dentro del repositorio solo ahí o en evaluacion/datos/, si no, fuera de él)")
    parser.add_argument("--corrida", help="id de la corrida, p. ej. A0-2026-12-r1 (por defecto, la fecha y hora)")
    parser.add_argument("--reanudar", type=Path, help="carpeta de una corrida interrumpida o parcial")
    parser.add_argument("--solo", help="ids separados por comas (subconjunto)")
    parser.add_argument("--max", type=int, dest="max_preguntas", help="como mucho N preguntas en esta pasada")
    parser.add_argument("--prompt", type=Path, help="archivo de texto con el prompt de sistema de la corrida "
                                                    "(por defecto, el de producción)")
    parser.add_argument("--top-k", type=int, help="fragmentos del RAG por consulta (por defecto RETRIEVAL_TOP_K)")
    parser.add_argument("--modelo", help="modelo del proveedor de LLM_PROVIDER para esta corrida (por defecto el "
                                          "configurado, p. ej. CEREBRAS_MODEL de evaluacion/compose.eval.yml)")
    parser.add_argument("--arquitectura", help="arquitectura de app/arquitecturas/ que se mide en esta corrida "
                                               "(por defecto «actual»; no se lee ARQUITECTURA del .env). Solo se "
                                               "evalúa su entrada «texto»; al reanudar, la de la corrida")
    parser.add_argument("--repetir-saturadas", action="store_true",
                        help="con --reanudar, vuelve a preguntar las que quedaron SATURADO (incluidas las sin "
                             "respuesta a tiempo), las de falla técnica (error) y aquellas en las que no "
                             "respondió el clasificador; lo pagado por el intento "
                             "anterior queda en consumo_bot.jsonl. Si una vuelve a quedar sin respuesta a "
                             "tiempo, cuenta como falla del bot")
    a = parser.parse_args(argv)
    return Opciones(banco=a.banco, salida=a.salida, copia_api=a.copia_api, sesion=a.sesion, pausa_s=a.pausa,
                    corrida=a.corrida, reanudar=a.reanudar,
                    solo=[x.strip() for x in a.solo.split(",") if x.strip()] if a.solo else None,
                    max_preguntas=a.max_preguntas, repetir_saturadas=a.repetir_saturadas,
                    prompt=a.prompt, top_k=a.top_k, modelo=a.modelo, arquitectura=a.arquitectura)


def _num(n: float | int | None, decimales: int = 0) -> str:
    """Número con formato colombiano: punto de miles y coma decimal."""
    if n is None:
        return "sin datos"
    texto = f"{n:,.{decimales}f}"
    return texto.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def _pct(parte: int, total: int) -> str:
    return f"{_num(100 * parte / total, 1)} %" if total else "sin datos"


def _segundos(s: float | None) -> str:
    return "sin datos" if s is None else f"{_num(s, 1)} s"


def ruta_para_mostrar(ruta: str | Path) -> str:
    """Una ruta relativa al repositorio (la carpeta de la corrida, la copia de evaluacion/datos/):
    sirve igual dentro del contenedor, donde el repositorio está en /app, y fuera. Si está fuera del
    repositorio, tal cual."""
    texto = str(ruta)
    try:
        return str(Path(ruta).resolve().relative_to(REPO))
    except ValueError:
        return texto


def _ids(ids, causas: dict[str, Any] | None = None) -> str:
    if causas is None:
        return ", ".join(ids)
    return ", ".join(f"{i} ({causas.get(i) or 'sin causa'})" for i in ids)


def _llamadas(n: int, clase: str) -> str:
    """«1 llamada cobrada», «3 llamadas rechazadas»."""
    return f"{_num(n)} {'llamada' if n == 1 else 'llamadas'} {clase if n == 1 else clase + 's'}"


def _preguntas(n: int) -> str:
    return f"{_num(n)} {'pregunta' if n == 1 else 'preguntas'}"


def lineas_errores_banco(errores: list[dict[str, str]]) -> str:
    """Una línea por pregunta con error del banco: «    - B99: <motivo>»."""
    return "\n".join(f"    - {x['id']}: {x['motivo']}" for x in errores)


def mensaje_errores_banco(exc: ErroresBanco) -> str:
    """Lo que se muestra cuando el banco tiene errores y la corrida no empieza (código 1)."""
    n = len(exc.errores)
    otra = (" con otro --corrida (la corrida que reanudabas era de otro banco: no se puede seguir)"
            if exc.reanudando else " (el mismo comando: no quedó carpeta de corrida)")
    return (f"ATENCIÓN: {_num(n)} {'pregunta NO puede correr' if n == 1 else 'preguntas NO pueden correr'} "
            "por un error del banco (no es falta de insumo). La corrida no empezó y no se gastó nada:\n"
            f"{lineas_errores_banco(exc.errores)}\n"
            f"Siguiente paso: corrige en el banco (o en la copia) las preguntas de arriba y vuelve a correr{otra}.")


def imprimir_resumen(doc: dict[str, Any], copia_api: Path | None = None) -> None:
    """Lo que la persona ve al terminar: qué se midió, cómo salió, cuánto consumió y qué sigue."""
    carpeta = ruta_para_mostrar(doc["_carpeta"])
    g, t, conf, llm = doc["global"], doc["totales_bot"], doc["configuracion"], doc["entorno"]["llm"]
    estado = {"completa": "completa", "parcial": "parcial: faltan preguntas"}.get(doc["corrida"]["estado"],
                                                                                  doc["corrida"]["estado"])
    print(f"Corrida {doc['corrida']['id']} ({estado}): {carpeta}")
    prompt = {"produccion": "de producción", "arquitectura": "de la arquitectura"}.get(
        conf["prompt_origen"], f"del archivo {conf.get('prompt_ruta')}")
    if conf.get("arquitectura"):
        print(f"  Arquitectura: {conf['arquitectura']} ({conf['arquitectura_sha256'][:8]}); solo se evalúa el chat "
              "(entrada «texto»): archivos, imágenes y grupos no")
    if conf.get("respaldos_ignorados"):
        print(f"  Respaldos del YAML ignorados (agentes): {', '.join(conf['respaldos_ignorados'])}")
    print(f"  Bot: {llm['proveedor']} · modelo {llm['modelo']} · prompt {prompt} ({conf['prompt_sha256'][:8]}) · "
          f"{conf['top_k']} fragmentos del RAG · parecido mínimo {_num(conf.get('min_score'), 2)}")
    if conf.get("clasificador"):
        umbrales = " · ".join(f"{paso} {_num(u, 2)}" for paso, u in conf["clasificador"]["umbrales"].items())
        print(f"  Clasificador: {conf['clasificador']['modelo']} · umbrales: {umbrales}")
    print(f"  Preguntas que corrieron: {_num(doc['ejecutadas'])} · chequeo automático: {_num(g['enrutamiento_ok'])} "
          f"de {_num(g['con_chequeo'])} bien ({_pct(g['enrutamiento_ok'], g['con_chequeo'])}; la calificación "
          "final la da el juez)")
    print(f"  Tiempo de respuesta: mediana {_segundos(g['latencia_p50_s'])} · el 95 % en menos de "
          f"{_segundos(g['latencia_p95_s'])}")
    if doc["saturados"]:
        print(f"  SATURADO (el proveedor no atendió o no respondió a tiempo; fuera de la precisión): "
              f"{_preguntas(len(doc['saturados']))} — {_ids(doc['saturados'], doc.get('causas_saturado') or {})}")
    if doc.get("fallos_bot"):
        print(f"  Respuestas fallidas del bot (el proveedor rechazó su petición o no respondió a tiempo dos "
              f"veces; cuentan como incorrectas): {_preguntas(len(doc['fallos_bot']))} — "
              f"{_ids(doc['fallos_bot'], doc['fallos_bot'])}")
    if doc["errores"]:
        print(f"  Falla técnica (la pregunta no terminó; fuera de la precisión): {_preguntas(len(doc['errores']))} — "
              f"{_ids(doc['errores'])}")
        por_mcp = [x["id"] for x in doc["resultados"] if x.get("error") and x.get("fallas_herramientas")]
        if por_mcp:
            print(f"    De ellas, {_num(len(por_mcp))} porque una herramienta MCP falló por infraestructura "
                  f"(no es el bot): {_ids(por_mcp)}. Revisa el servicio mcp-backend antes de repetirlas.")
    if doc["provisionales"]["ids"]:
        print(f"  En prueba (aparte, fuera de la precisión): {_ids(doc['provisionales']['ids'])}")
    pagado = t.get("pagado") or {}
    # Llamadas pagadas = solo las cobradas (las que cuadran con los tokens); las rechazadas sin
    # cobro y las de consumo desconocido van aparte.
    cobradas = pagado.get("llamadas_cobradas", pagado.get("llamadas", t["llamadas_llm"]))
    rechazadas = pagado.get("llamadas_rechazadas") or 0
    proveedor = str(llm.get("proveedor") or "proveedor").capitalize()
    print(f"  Consumo pagado del bot ({ARCHIVO_CONSUMO_BOT}, con reintentos e interrumpidas; el que se "
          f"contrasta con el panel de {proveedor}): {_llamadas(cobradas, 'cobrada')} al modelo, "
          f"{_num(pagado.get('tokens_entrada', t['tokens_entrada']))} tokens de entrada y "
          f"{_num(pagado.get('tokens_salida', t['tokens_salida']))} de salida"
          + (f"; además, {_llamadas(rechazadas, 'rechazada')} por el proveedor sin cobro" if rechazadas else "")
          + ".")
    print(f"  Detalle: preguntas medidas {_num(g['tokens_entrada'])} + {_num(g['tokens_salida'])} tokens "
          f"(entrada + salida) · todo lo que corrió (con turnos previos, en prueba y falta de insumo) "
          f"{_num(t['tokens_entrada'])} + {_num(t['tokens_salida'])}. El costo en dólares lo calcula el informe "
          "con el precio de cada modelo.")
    partes: dict[str, int] = {}
    for x in doc.get("resultados") or []:
        for parte, suyo in (x.get("consumo_por_componente") or {}).items():
            partes[parte] = partes.get(parte, 0) + suyo["tokens_entrada"] + suyo["tokens_salida"]
    if len(partes) > 1:
        print("  Tokens por componente (sin turnos previos): " + " · ".join(
            f"{parte.removeprefix(PREFIJO_AGENTE) or 'sin dato'} {_num(n)}" for parte, n in partes.items()))
    perdidas = (pagado.get("llamadas_consumo_desconocido", pagado.get("consumo_perdido"))
                or len(t["consumo_perdido"]))
    if perdidas:
        print(f"  Aviso: no se conoce el consumo de {_num(perdidas)} {'llamada' if perdidas == 1 else 'llamadas'} "
              "(sin respuesta a tiempo, cortadas o con error) que pudieron cobrarse; el consumo pagado puede ser "
              f"mayor: contrástalo con el panel de {proveedor}.")
    for aviso in doc.get("avisos") or []:
        print(f"  Aviso: {aviso}")
    manuales = set(doc["omitidas_por_pieza"].get("telegram_grupo", []))
    falta = [x for x in doc["falta_insumo"] if x["id"] not in manuales]
    if falta:
        print("  Falta de insumo (aparte, fuera de la precisión): " + ", ".join(
            f"{x['id']} ({'corrió' if x['corrio'] else 'no corrió'})" for x in falta))
    if manuales:
        print(f"  Pruebas manuales (grupos de Telegram, no se ejecutan): {', '.join(sorted(manuales))}")
    if doc.get("errores_banco"):
        n = len(doc["errores_banco"])
        print(f"\n  ATENCIÓN: {_num(n)} {'pregunta NO corrió' if n == 1 else 'preguntas NO corrieron'} por un "
              "error del banco (no es falta de insumo). Estos números no sirven todavía:")
        print(lineas_errores_banco(doc["errores_banco"]))
    print("\nSiguiente paso:")
    pasos: list[tuple[str, str | None]] = []
    if doc.get("errores_banco"):
        # Con el banco corregido cambia su huella: la corrida no se puede reanudar, se repite.
        pasos.append(("Corrige en el banco (o en la copia) las preguntas de arriba y vuelve a correr con otro "
                      "--corrida. No juzgues esta corrida.", None))
    else:
        if doc["corrida"]["estado"] != "completa":
            pasos.append(("Termina las preguntas que faltan (no repite las hechas), en el mismo entorno en que "
                          "corriste esta:", f"python -m evaluacion.ejecutar --reanudar {carpeta}"))
        sin_jev = any(x.get("fallas_clasificador") for x in doc.get("resultados") or [])
        if doc["saturados"] or doc["errores"] or sin_jev:
            pasos.append((f"Si el proveedor ya se recuperó, repite las SATURADO{',' if sin_jev else ' y'} las de falla "
                          f"técnica{' y las que quedaron sin clasificador' if sin_jev else ''} antes de "
                          "juzgar (lo pagado queda en el libro):",
                          f"python -m evaluacion.ejecutar --reanudar {carpeta} --repetir-saturadas"))
        if doc.get("copia_api"):
            copia = ruta_para_mostrar(copia_api or doc["copia_api"]["ruta"])
            pasos.append(("Si es la última repetición, comprueba que los datos de la API no cambiaron "
                          "(fuera de Docker):",
                          f".venv/bin/python -m evaluacion.verificar_copia --copia {copia} --corrida {carpeta}"))
        pasos.append(("Califica las respuestas con el juez (gasta crédito: hazlo con permiso):",
                      f".venv/bin/python -m evaluacion.juez --judge {carpeta}"))
    for n, (texto, comando) in enumerate(pasos, start=1):
        print(f"  {n}. {texto}" + (f"\n     {comando}" if comando else ""))


def main(argv: list[str] | None = None) -> int:
    op = _opciones(argv)
    try:
        doc = ejecutar(op)
    except EntornoInvalido as exc:
        print(exc, file=sys.stderr)
        return 2
    except ErroresBanco as exc:
        print(mensaje_errores_banco(exc), file=sys.stderr)
        return 1
    except CorridaDetenida as exc:
        print(f"\nNo se pudo seguir con la evaluación: {exc}. La corrida se paró para no seguir gastando "
              f"(lo pagado quedó en {ARCHIVO_CONSUMO_BOT}). Cuando lo corrijas, sigue sin repetir lo hecho:\n"
              f"  python -m evaluacion.ejecutar --reanudar {ruta_para_mostrar(exc.carpeta)} --repetir-saturadas",
              file=sys.stderr)
        return 2
    except CorridaInterrumpida as exc:
        print(f"\nCorrida interrumpida. Lo ya pagado quedó en {ARCHIVO_CONSUMO_BOT}. Para seguir sin repetir "
              f"preguntas:\n  python -m evaluacion.ejecutar --reanudar {ruta_para_mostrar(str(exc))}", file=sys.stderr)
        return 130
    except OSError as exc:
        print(mensaje_error_so(exc, "Revisa que la ruta exista y que tu usuario pueda escribir en ella (o usa --salida con otra carpeta)."), file=sys.stderr)
        return 2
    imprimir_resumen(doc, op.copia_api)
    return 1 if doc.get("errores_banco") else 0


if __name__ == "__main__":
    sys.exit(main())
