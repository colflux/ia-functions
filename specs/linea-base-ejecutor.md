# Ejecutor de la línea base (v0)

## Qué hace

`python -m evaluacion.ejecutar` corre el banco de `evaluacion/banco/` contra el bot actual dentro del
proceso: el orquestador sale de `container.get_orchestrator()`, armado después de envolver el
`LLMProvider` con `evaluacion.medicion.LLMMedido` (se limpian las `lru_cache` del container y se
restauran al terminar). No cambia código de la app. Guía: `evaluacion/GUIA_CORRIDA.txt`.

## Decisiones

- **Herramientas usadas = `respond()["tools_used"]`**, no `ModelReply.tool_calls`: el código añade
  herramientas que el modelo no pide (diccionario previo y `consultar_tambien`).
- **Consumo**: el decorador anota por llamada solo proveedor, modelo, tokens, latencia y costo (de
  `ModelReply.consumo`). Una respuesta fija queda con 0 llamadas, 0 tokens y costo 0, sin error ni
  «sin usage». Solo se mide el último turno de una conversación.
- **Entorno verificado antes de preguntar**, y registrado: un único proveedor (`LLM_RESPALDO` vacío)
  con su llave, `WIKI_URL` vacía, `BUCKET_NAME` vacío, `EVAL_BASE_DESECHABLE=1`, embeddings explícitos
  y coherentes con la base (sin fragmentos sin vector), filas de wiki > 0, diccionario y anexos
  cargados si el banco los usa, herramientas MCP presentes, sha256 y fecha de `search_index.json`.
  Una fuente ausente aborta («falta tal fuente») para no confundirla con mala precisión; una pieza que
  depende de la corrida (sesión, Telegram, archivo del anexo, copia de la API) omite y marca.
- **Datos reales sin escribir**: marcadores y valores de `dato: sí` se calculan con referencias
  `copia:<ruta>|<pasos>` sobre una copia local de los GET de la API pública con sha256 verificado.
- **Guardias en el proceso**: bloquean INSERT/UPDATE/DELETE en `mediciones_chat`, grupos,
  `ubicaciones_personas`, `descripciones_en_curso` y `document_chunks` (salvo en preparar anexos), DDL
  destructivo, todo lo que no sea GET al backend y `/api/ia-carga/*`. «confirmo» y equivalentes nunca
  se envían: la pregunta se omite y se marca.
- **Sesión simulada**: `DirectorioSesionSimulada` reemplaza a `BackendUserDirectory` solo en el proceso
  del ejecutor; da nivel reportador ante un token centinela aleatorio por corrida.
- **SATURADO** no cuenta como incorrecta ni como rechazo; **B36, M08** y las `provisional` van aparte.
- **Reanudable**: `avance.jsonl` por pregunta; reanudar con otro proveedor, modelo, embeddings, banco o
  copia se rechaza. Las llaves configuradas se quitan de todo lo que se escribe.
- **Configuración por corrida** (corridas A1–A3): `--prompt <archivo>`, `--top-k N` y `--modelo <nombre>`.
  Se inyectan por constructor: `AgentOrchestrator(system_prompt=...)` y `RagToolProvider(top_k=...)`,
  armados con `container.armar_orquestador()` y `container.armar_tool_registry(top_k=...)`; `/chat`
  y sus esquemas no cambian (`get_orchestrator()` y `get_tool_registry()` llaman a los mismos
  armadores sin argumentos). El modelo cambia dentro del proveedor de `LLM_PROVIDER` (no el proveedor)
  y se restaura al salir. Sin las tres opciones corre exactamente la línea base v0.
  `corrida.json` trae `configuracion` (origen y sha256 del prompt, top_k, modelo; nunca el texto del
  prompt). Reanudar con otro prompt, top_k o modelo se rechaza.
- **Consumo con origen `evaluacion`**: cada pregunta corre dentro de
  `en_conversacion(<uuid>, usuario, "evaluacion")`, así `consumo_llm` guarda la corrida con ese origen y
  una conversación (UUID) por pregunta, con el usuario sintético `eval-<corrida>-<id>-…`. La alerta diaria solo suma «produccion».
  Ejemplo A1: `python -m evaluacion.ejecutar --corrida A1 --prompt ~/colflux-eval/prompt_a1.txt --top-k 6`.

## Pendiente

- La captura de la copia de la API (`evaluacion.capturar_api`) es de la subtarea de entrega local;
  debe escribir el formato de `evaluacion/copia_api.py` y puede usar `rutas_requeridas(banco)`.
- Las preguntas `telegram_grupo` quedan omitidas; marcarlas como «prueba manual» es de esa subtarea.
