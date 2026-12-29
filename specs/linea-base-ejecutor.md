# Ejecutor de la línea base (v0)

## Qué hace

`python -m evaluacion.ejecutar` corre el banco de `evaluacion/banco/` contra el bot actual dentro del
proceso: el orquestador sale de `container.armar_orquestador()`, armado después de envolver con
`evaluacion.medicion.LLMMedido` el modelo de cada agente de chat (se limpian las `lru_cache` del
container y se restauran al terminar). No cambia código de la app. Guía: `evaluacion/GUIA_CORRIDA.txt`.

## Elegir la arquitectura

`--arquitectura <nombre>` mide `app/arquitecturas/<nombre>.yaml`
([formato](arquitectura-modular.md)) solo en esa corrida. Sin ella es `actual`: el ejecutor no lee
`ARQUITECTURA` del `.env` (`compose.eval.yml` fija `actual` para la api del compose).

**El banco solo mide el chat.** De la arquitectura se usa la entrada `texto`; archivos, imágenes y
grupos no se evalúan (lo dicen la guía, la consola y el informe).

- **Registro** (`corrida.json` → `configuracion`): `arquitectura`, `arquitectura_sha256` (el YAML y
  sus fragmentos de prompt), `agentes` (por agente de chat: `prompt_sha256` del prompt que usó,
  `proveedor` y `modelo`) y `respaldos_ignorados`. Con varios agentes, `entorno.llm.proveedor` y
  `modelo` los listan separados por comas, y `prompt_sha256` resume las huellas de todos.
- **Modelos**: `env_texto` usa `LLM_PROVIDER`; cada perfil, su proveedor y modelo, medidos por el
  mismo medidor (ninguna llamada se cuenta dos veces y las rechazadas también llevan proveedor y
  modelo). Los respaldos de los perfiles se ignoran: si uno respondiera, se mezclarían modelos.
  `LLM_RESPALDO` sigue teniendo que estar vacío.
- **Antes de la primera pregunta** abortan (código 2, sin carpeta ni gasto): arquitectura
  inexistente o inválida; falta la llave de un proveedor de un agente de chat (la de Gemini no se
  pide por el agente de imágenes); `--prompt` con varios agentes de chat; `--modelo` si algún agente
  de chat usa un perfil.
- **Reanudar** con otra arquitectura, otra huella u otro modelo de un agente se rechaza. El informe
  no junta repeticiones de arquitecturas distintas.
- **Corridas anteriores a estos campos**: se reanudan (solo como `actual`), se juzgan y entran al
  informe igual, sin añadirles una arquitectura. Entre sí se juntan; mezcladas con corridas que sí
  la registran, no. `--comparar-con` sí compara informes de ambos formatos.

## Decisiones

- **Herramientas usadas = `respond()["tools_used"]`**, no `ModelReply.tool_calls`: el código añade
  herramientas que el modelo no pide (diccionario previo y `consultar_tambien`). Cuáles pidió el modelo
  queda aparte, en `herramientas_pedidas` (del `Rastro`): lo que consultó el código no cuenta como de más.
- **Consumo**: el decorador anota por llamada solo proveedor, modelo, tokens, latencia y costo (de
  `ModelReply.consumo`). Una respuesta fija queda con 0 llamadas, 0 tokens y costo 0, sin error ni
  «sin usage». Solo se mide el último turno de una conversación.
- **Entorno verificado antes de preguntar**, y registrado: sin respaldos (`LLM_RESPALDO` vacío), la
  llave del proveedor de cada agente de chat, `WIKI_URL` vacía, `BUCKET_NAME` vacío, `EVAL_BASE_DESECHABLE=1`, embeddings explícitos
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
  y se restaura al salir. Sin las tres opciones ni `--arquitectura` corre exactamente la línea base v0.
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
