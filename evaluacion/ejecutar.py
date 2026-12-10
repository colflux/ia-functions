"""Ejecutor de la línea base: corre el banco contra el bot actual, dentro del proceso.

Usa el orquestador del container (``get_orchestrator()``) con el LLMProvider envuelto por
``LLMMedido`` antes de armarlo, así que mide exactamente lo que /chat hace. Pregunta una
por una, sin paralelismo y con una pausa configurable (la API pública usa la base
compartida), con un usuario distinto por pregunta. Se puede interrumpir y reanudar.

    python -m evaluacion.ejecutar --banco evaluacion/banco/ --copia-api ~/colflux-eval/copia_api.json \
        --sesion simulada --pausa 3
    python -m evaluacion.ejecutar --reanudar evaluacion/resultados/<corrida>

Guía completa: evaluacion/GUIA_CORRIDA.txt. Esquema del resultado: evaluacion/esquema.py.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import uuid
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.domain.services.consumo import ORIGEN_EVALUACION, en_conversacion
from evaluacion.banco import CARPETA_BANCO, Banco, ErrorBanco, Pregunta, cargar_banco, sha256_banco
from evaluacion.copia_api import PIEZA as PIEZA_COPIA, CopiaApi, ErrorCopia, Relleno, cargar_copia, rellenar
from evaluacion.corrida import (
    Seleccion, es_provisional, evaluar_respuesta, marcar_saturado, resolver_anexos, resumen_corrida, seleccionar,
)
from evaluacion.entorno import EntornoInvalido, url_wiki, verificar
from evaluacion.esquema import (
    ARCHIVO_AVANCE, ARCHIVO_CORRIDA, ARCHIVO_PREGUNTAS_CSV, ARCHIVO_RESUMEN_CSV, ESQUEMA, ResultadoPregunta,
    csv_preguntas, csv_resumen, escribir_atomico, leer_avance,
)
from evaluacion.guardias import (
    DirectorioSesionSimulada, GuardiaBaseDatos, GuardiaHttp, Redactor, es_confirmacion, token_centinela,
)

RESULTADOS = Path(__file__).parent / "resultados"
PIEZA_CONFIRMO = "confirmo"
PIEZA_MARCADOR = "parametros"
_MARCADOR = re.compile(r"\{(\w+)\}")
# Funciones del container que dependen del proveedor o del directorio de usuarios.
_CACHES = ("get_llm_provider", "get_tool_registry", "get_orchestrator", "get_carga_documentos")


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
    # Configuración por corrida (None = la de producción, o sea la línea base v0).
    prompt: Path | None = None    # archivo de texto con el prompt de sistema
    top_k: int | None = None      # fragmentos que devuelve el RAG
    modelo: str | None = None     # modelo del proveedor configurado (no cambia de proveedor)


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


class CorridaInterrumpida(KeyboardInterrupt):
    pass


@contextmanager
def app_en_proceso(sesion_simulada: bool, prompt: str | None = None, top_k: int | None = None,
                   modelo: str | None = None):
    """Arma el orquestador del container con el proveedor medido, las guardias y, si se
    pide, la sesión simulada. Al salir deja el container como estaba.

    ``prompt``, ``top_k`` y ``modelo`` se inyectan por constructor (``armar_orquestador`` y
    ``armar_tool_registry``); sin ellos se usa exactamente lo de producción (línea base v0).
    El modelo se fija en la configuración del proveedor elegido y se restaura al salir."""
    from app.bootstrap import container as c
    from app.config import settings
    from evaluacion.medicion import LLMMedido

    campo_modelo = f"{(settings.llm_provider or '').strip().lower()}_model"
    if modelo and not hasattr(settings, campo_modelo):
        raise EntornoInvalido([f"--modelo: LLM_PROVIDER «{settings.llm_provider}» no tiene un modelo configurable"])
    modelo_original = getattr(settings, campo_modelo, None)
    guardia_bd = GuardiaBaseDatos().instalar()
    guardia_http = GuardiaHttp(settings.backend_api_base_url).instalar()
    originales = {n: getattr(c, n) for n in ("get_llm_provider", "BackendUserDirectory")}
    centinela = token_centinela() if sesion_simulada else None
    try:
        if modelo:
            setattr(settings, campo_modelo, modelo)
        for nombre in _CACHES:
            getattr(c, nombre).cache_clear()
        if sesion_simulada:
            directorio = DirectorioSesionSimulada(centinela)
            c.BackendUserDirectory = lambda *a, **k: directorio
        medido = LLMMedido(originales["get_llm_provider"]())
        c.get_llm_provider = lambda: medido
        if top_k is None and prompt is None:
            orquestador, registro = c.get_orchestrator(), c.get_tool_registry()
        else:
            registro = c.armar_tool_registry(top_k=top_k)
            orquestador = c.armar_orquestador(registro, prompt)
        yield Proceso(orquestador, registro, medido, centinela, guardia_bd, guardia_http)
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
        if relleno.falta:
            sel.omitir(p, PIEZA_COPIA, f"falta copia_api: {relleno.falta}")
            continue
        turnos = [_sustituir(t["texto"], relleno.parametros) for t in p.conversacion if t["rol"] == "usuario"]
        final = _sustituir(p.texto or "", relleno.parametros)
        sueltos = sorted({m for t in [*turnos, final] for m in _MARCADOR.findall(t)})
        if sueltos:
            sel.omitir(p, PIEZA_MARCADOR, f"marcadores sin valor: {', '.join(sueltos)}")
            continue
        if any(es_confirmacion(t) for t in [*turnos, final]):
            sel.omitir(p, PIEZA_CONFIRMO, "la pregunta envía «confirmo» o equivalente: nunca se envía")
            continue
        listas.append(Preparada(p, turnos, final, relleno))
    return listas


def preguntar(prep: Preparada, proc: Proceso, corrida_id: str, pausa_s: float,
              dormir: Callable[[float], None]) -> ResultadoPregunta:
    p = prep.pregunta
    usuario = f"eval-{corrida_id}-{p.id}-{secrets.token_hex(3)}"
    conversacion = str(uuid.uuid4())
    autorizacion = proc.centinela if p.sesion else None
    bloqueos_antes = (len(proc.guardia_bd.bloqueos), len(proc.guardia_http.bloqueos))
    inicio = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        # Origen «evaluacion»: el consumo de la corrida queda aparte y no dispara la alerta de
        # producción. Una conversación por pregunta: consumo_llm.conversacion_id es UUID.
        with en_conversacion(conversacion, usuario, ORIGEN_EVALUACION):
            for turno in prep.turnos:  # mismo usuario y en orden; no se miden
                proc.medido.iniciar()
                proc.orquestador.respond(turno, usuario, autorizacion)
                proc.medido.tomar()
                dormir(pausa_s)
            proc.medido.iniciar()
            t0 = time.monotonic()
            salida = proc.orquestador.respond(prep.final, usuario, autorizacion)
            latencia = round(time.monotonic() - t0, 3)
            llamadas = proc.medido.tomar()
    except Exception as exc:  # una falla de infraestructura no es una respuesta del bot
        proc.medido.tomar()
        r = ResultadoPregunta(id=p.id, tipo=p.tipo, respuesta="", error=f"{type(exc).__name__}: {exc}",
                              provisional=es_provisional(p), costo_usd=None)
    else:
        fuentes = [s.get("source", "") for s in salida.get("sources") or [] if isinstance(s, dict)]
        r = evaluar_respuesta(p, salida.get("answer") or "", list(salida.get("tools_used") or []),
                              fuentes=fuentes, valores=prep.relleno.valores_esperados, url_wiki=url_wiki())
        r.propuesta_pendiente = bool(salida.get("pending_confirmation"))
        r.latencia_s = latencia
        _consumo(r, llamadas)
        marcar_saturado(r, r.saturado or any(l.saturado for l in llamadas))
    r.texto_enviado, r.turnos_previos, r.usuario, r.inicio = prep.final, len(prep.turnos), usuario, inicio
    r.sesion = "simulada" if autorizacion else None
    r.escrituras_bloqueadas = (proc.guardia_bd.bloqueos[bloqueos_antes[0]:]
                               + proc.guardia_http.bloqueos[bloqueos_antes[1]:])
    return r


def _consumo(r: ResultadoPregunta, llamadas) -> None:
    from dataclasses import asdict

    r.llamadas = [asdict(l) for l in llamadas]
    r.llamadas_llm = len(llamadas)
    r.respuesta_fija = not llamadas
    r.tokens_entrada = sum(l.tokens_entrada for l in llamadas)
    r.tokens_salida = sum(l.tokens_salida for l in llamadas)
    r.tokens_total = r.tokens_entrada + r.tokens_salida
    costos = [l.costo_usd for l in llamadas if not l.saturado]
    r.costo_usd = None if any(c is None for c in costos) else round(sum(costos), 8)
    r.tokens_estimados = any(l.estimado for l in llamadas)
    r.sin_usage = any(l.sin_usage for l in llamadas)
    r.latencia_llm_s = round(sum(l.latencia_s for l in llamadas), 3)
    r.proveedores = sorted({l.proveedor for l in llamadas if l.proveedor})
    r.modelos = sorted({l.modelo for l in llamadas if l.modelo})


def _leer_prompt(ruta: Path | None) -> str | None:
    if ruta is None:
        return None
    try:
        texto = Path(ruta).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise EntornoInvalido([f"--prompt: no se pudo leer {ruta}: {exc}"]) from exc
    if not texto:
        raise EntornoInvalido([f"--prompt: {ruta} está vacío"])
    return texto


def _configuracion(op: Opciones, texto_prompt: str | None, registro: dict[str, Any]) -> dict[str, Any]:
    """Qué se midió: prompt (solo su huella y ruta, no el texto), top_k y modelo. Sin
    inyecciones es la línea base v0: el prompt, el top_k y el modelo de producción."""
    from app.config import settings
    from app.domain.services.agent_orchestrator import SYSTEM_PROMPT

    efectivo = texto_prompt or SYSTEM_PROMPT
    return {
        "prompt_origen": "archivo" if texto_prompt else "produccion",
        "prompt_ruta": str(op.prompt) if op.prompt else None,
        "prompt_sha256": hashlib.sha256(efectivo.encode("utf-8")).hexdigest(),
        "top_k": op.top_k if op.top_k is not None else settings.retrieval_top_k,
        "top_k_inyectado": op.top_k,
        "modelo": (registro.get("llm") or {}).get("modelo"),
        "modelo_inyectado": op.modelo,
        "origen_consumo": ORIGEN_EVALUACION,
    }


def _compatible(anterior: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    """Lo que cambió entre la corrida a reanudar y el entorno de ahora."""
    def toma(d, *camino):
        for c in camino:
            d = (d or {}).get(c) if isinstance(d, dict) else None
        return d

    claves = [("entorno", "llm", "proveedor"), ("entorno", "llm", "modelo"), ("entorno", "embeddings", "modelo"),
              ("entorno", "embeddings", "dimension"), ("corrida", "banco", "sha256"), ("copia_api", "sha256"),
              ("entorno", "sesion")]
    cambios = [".".join(c) for c in claves if toma(anterior, *c) != toma(actual, *c)]
    if anterior.get("configuracion") is not None:  # las corridas v0 viejas no la traen
        cambios += [f"configuracion.{k}" for k in ("prompt_sha256", "top_k", "modelo")
                    if anterior["configuracion"].get(k) != actual["configuracion"].get(k)]
    return cambios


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
        anterior = json.loads((carpeta / ARCHIVO_CORRIDA).read_text(encoding="utf-8"))
        previas = anterior.get("corrida", {})
        corrida_id = previas["id"]
        op.banco = Path(previas["banco"]["ruta"]) if op.banco == CARPETA_BANCO else op.banco
        if op.copia_api is None and anterior.get("copia_api"):
            op.copia_api = Path(anterior["copia_api"]["ruta"])
        op.sesion = anterior.get("entorno", {}).get("sesion", op.sesion)
        op.solo = op.solo or (previas.get("opciones") or {}).get("solo")
        conf = anterior.get("configuracion") or {}
        op.prompt = op.prompt or (Path(conf["prompt_ruta"]) if conf.get("prompt_ruta") else None)
        op.top_k = op.top_k if op.top_k is not None else conf.get("top_k_inyectado")
        op.modelo = op.modelo or conf.get("modelo_inyectado")
    else:
        anterior = None
        corrida_id = op.corrida or datetime.now().strftime("%Y%m%d-%H%M%S")
        if not re.fullmatch(r"[\w.-]+", corrida_id):
            raise ValueError("el id de la corrida solo admite letras, números, «.», «-» y «_»")
        carpeta = Path(op.salida) / corrida_id
        if (carpeta / ARCHIVO_CORRIDA).exists():
            raise EntornoInvalido([f"la corrida {corrida_id} ya existe en {carpeta}: usa --reanudar {carpeta} "
                                   "o otro --corrida"])
    if op.sesion not in ("simulada", "ninguna"):
        raise ValueError("--sesion debe ser «simulada» o «ninguna»")

    try:
        banco: Banco = cargar_banco(op.banco)
    except (ErrorBanco, OSError) as exc:
        raise EntornoInvalido([f"falta un banco válido en {op.banco}: {exc}"]) from exc
    try:
        copia = cargar_copia(op.copia_api) if op.copia_api else None
    except ErrorCopia as exc:
        raise EntornoInvalido([str(exc)]) from exc
    anexos = resolver_anexos()
    simulada = op.sesion == "simulada"
    sesiones = {"reportador"} if simulada else set()
    redactor = Redactor()
    texto_prompt = _leer_prompt(op.prompt)
    if op.top_k is not None and op.top_k < 1:
        raise EntornoInvalido(["--top-k debe ser un entero mayor o igual a 1"])

    with app_en_proceso(simulada, texto_prompt, op.top_k, op.modelo) as proc:
        # Primero lo que se ejecutaría con todas las fuentes, para saber qué verificar.
        candidatas = seleccionar(banco, anexos=anexos, sesiones_disponibles=sesiones,
                                 piezas_disponibles={"wiki", "diccionario", "datos_api",
                                                     *(["sesion_reportador"] if simulada else [])})
        elegidas = [p for p in candidatas.ejecutar if not op.solo or p.id in op.solo]
        entorno = verificar(elegidas, sesion_simulada=simulada, registro_herramientas=proc.registro,
                            anexos=anexos, obtener_indice=obtener_indice)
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
            "banco": {"ruta": str(op.banco), "sha256": sha256_banco(op.banco), "preguntas": len(banco.preguntas)},
            "opciones": {"pausa_s": op.pausa_s, "sesion": op.sesion, "solo": op.solo,
                         "max_preguntas": op.max_preguntas},
            "reanudaciones": (anterior or {}).get("corrida", {}).get("reanudaciones", -1) + 1,
        }
        cabecera = {"esquema": ESQUEMA, "corrida": corrida, "entorno": entorno.registro,
                    "configuracion": _configuracion(op, texto_prompt, entorno.registro),
                    "copia_api": copia.registro() if copia else None,
                    "valores_calculados": {pr.pregunta.id: {"parametros": pr.relleno.parametros,
                                                            "valores_esperados": pr.relleno.valores_esperados}
                                           for pr in preparadas if pr.relleno.referencias}}
        if anterior is not None:
            cambios = _compatible(anterior, cabecera)
            if cambios:
                raise EntornoInvalido([f"la corrida {corrida_id} no se puede reanudar: cambió {', '.join(cambios)}"])
        carpeta.mkdir(parents=True, exist_ok=True)
        avance = carpeta / ARCHIVO_AVANCE
        hechos = leer_avance(avance)
        if op.repetir_saturadas:
            hechos = {k: v for k, v in hechos.items() if not v.get("saturado")}
        ids_vigentes = {pr.pregunta.id for pr in preparadas}

        def documento() -> dict[str, Any]:
            resultados = [hechos[pr.pregunta.id] for pr in preparadas if pr.pregunta.id in hechos]
            doc = {**cabecera, **resumen_corrida(banco, sel, resultados)}
            doc["proveedores_observados"] = sorted({x for r in resultados for x in r.get("proveedores") or []})
            doc["modelos_observados"] = sorted({x for r in resultados for x in r.get("modelos") or []})
            doc["llamadas_backend_en_proceso"] = len(proc.guardia_http.llamadas_backend)
            doc["escrituras_bloqueadas"] = proc.guardia_bd.bloqueos + proc.guardia_http.bloqueos
            return doc

        pendientes = [pr for pr in preparadas if pr.pregunta.id not in hechos]
        if op.max_preguntas is not None:
            pendientes = pendientes[:op.max_preguntas]
        _escribir(carpeta, documento(), redactor)
        try:
            for i, prep in enumerate(pendientes):
                r = preguntar(prep, proc, corrida_id, op.pausa_s, dormir)
                fila = redactor.datos(r.como_dict())
                with avance.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(fila, ensure_ascii=False) + "\n")
                hechos[r.id] = fila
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


def _opciones(argv: list[str] | None) -> Opciones:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--banco", type=Path, default=Path(os.environ.get("EVAL_BANCO") or CARPETA_BANCO),
                        help="YAML del banco o carpeta con los YAML (por defecto evaluacion/banco/)")
    parser.add_argument("--copia-api", type=Path, default=os.environ.get("EVAL_COPIA_API") or None,
                        help="copia local de los GET de la API pública (con su sha256)")
    parser.add_argument("--sesion", choices=("simulada", "ninguna"), default=os.environ.get("EVAL_SESION", "ninguna"),
                        help="simulada: las preguntas con sesión van con un reportador simulado en el proceso")
    parser.add_argument("--pausa", type=float, default=float(os.environ.get("EVAL_PAUSA_S", "2")),
                        help="segundos entre mensajes (por defecto 2; EVAL_PAUSA_S)")
    parser.add_argument("--salida", type=Path, default=RESULTADOS)
    parser.add_argument("--corrida", help="id de la corrida (por defecto, la fecha y hora)")
    parser.add_argument("--reanudar", type=Path, help="carpeta de una corrida interrumpida")
    parser.add_argument("--solo", help="ids separados por comas (subconjunto)")
    parser.add_argument("--max", type=int, dest="max_preguntas", help="como mucho N preguntas en esta pasada")
    parser.add_argument("--prompt", type=Path, help="archivo de texto con el prompt de sistema de la corrida "
                                                    "(por defecto, el de producción)")
    parser.add_argument("--top-k", type=int, help="fragmentos del RAG por consulta (por defecto RETRIEVAL_TOP_K)")
    parser.add_argument("--modelo", help="modelo del proveedor de LLM_PROVIDER para esta corrida (por defecto el .env)")
    parser.add_argument("--repetir-saturadas", action="store_true",
                        help="al reanudar, vuelve a preguntar las que quedaron SATURADO")
    a = parser.parse_args(argv)
    return Opciones(banco=a.banco, salida=a.salida, copia_api=a.copia_api, sesion=a.sesion, pausa_s=a.pausa,
                    corrida=a.corrida, reanudar=a.reanudar,
                    solo=[x.strip() for x in a.solo.split(",") if x.strip()] if a.solo else None,
                    max_preguntas=a.max_preguntas, repetir_saturadas=a.repetir_saturadas,
                    prompt=a.prompt, top_k=a.top_k, modelo=a.modelo)


def main(argv: list[str] | None = None) -> int:
    op = _opciones(argv)
    try:
        doc = ejecutar(op)
    except EntornoInvalido as exc:
        print(exc, file=sys.stderr)
        return 2
    except CorridaInterrumpida as exc:
        print(f"\nCorrida interrumpida. Para seguir sin repetir preguntas:\n"
              f"  python -m evaluacion.ejecutar --reanudar {exc}", file=sys.stderr)
        return 130
    g = doc["global"]
    print(f"Corrida {doc['corrida']['id']} ({doc['corrida']['estado']}): {doc['_carpeta']}")
    print(f"  Proveedor {doc['entorno']['llm']['proveedor']} · modelo {doc['entorno']['llm']['modelo']}")
    conf = doc["configuracion"]
    print(f"  Prompt {conf['prompt_origen']} ({conf['prompt_sha256'][:8]}) · top_k {conf['top_k']}")
    print(f"  Ejecutadas {doc['ejecutadas']} · precisión de enrutamiento {g['precision_enrutamiento']} "
          f"({g['enrutamiento_ok']}/{g['con_chequeo']}) · rechazos falsos {g['rechazos_falsos']}/{g['base_rechazo']}")
    print(f"  Tokens {g['tokens_total']} · costo USD {g['costo_usd']}{' (incompleto)' if g['costo_incompleto'] else ''}"
          f" · latencia p50 {g['latencia_p50_s']} s, p95 {g['latencia_p95_s']} s")
    print(f"  SATURADO {len(doc['saturados'])} · errores {len(doc['errores'])} · omitidas "
          f"{sum(len(v) for v in doc['omitidas_por_pieza'].values())} · provisionales {doc['provisionales']['ids']}")
    manuales = doc["omitidas_por_pieza"].get("telegram_grupo", [])
    if manuales:
        print(f"  Pruebas manuales (grupos de Telegram, no se ejecutan): {', '.join(manuales)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
