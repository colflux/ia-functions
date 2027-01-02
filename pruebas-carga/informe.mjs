// Arma informe.html con todas las corridas de resultados/. Los hallazgos de cada corrida van en su hallazgos.json.
//   node informe.mjs
import { readdirSync, readFileSync, writeFileSync, existsSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
const AQUI = dirname(fileURLToPath(import.meta.url)), R = join(AQUI, 'resultados');
const leer = (p) => JSON.parse(readFileSync(p, 'utf8'));
const e = (t) => String(t ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const n = (x, d = 1) => Number(x).toLocaleString('es-CO', { minimumFractionDigits: d, maximumFractionDigits: d });
const fecha = (iso) => new Date(iso).toLocaleString('es-CO', { timeZone: 'America/Bogota', dateStyle: 'long', timeStyle: 'short' });

const corridas = readdirSync(R).sort().filter((c) => existsSync(join(R, c, 'resultado.json'))).map((c) => {
  const r = leer(join(R, c, 'resultado.json'));
  r.muestras = readFileSync(join(R, c, 'maquina.jsonl'), 'utf8').trim().split('\n').map(JSON.parse);
  r.texto = existsSync(join(R, c, 'hallazgos.json')) ? leer(join(R, c, 'hallazgos.json')) : null;
  return r;
}).filter((r) => r.niveles.length > 1);
if (!corridas.length) throw new Error('todavía no hay corridas de varios niveles');
const u = corridas.findLast((r) => r.texto);
if (!u) throw new Error('falta hallazgos.json en la corrida que se quiere mostrar');
// "corridas" en hallazgos.json junta varias corridas en la tabla principal; si un nivel se repite, vale la primera.
const juntas = (u.texto.corridas ?? [u.corrida]).map((c) => corridas.find((r) => r.corrida === c) ?? (() => { throw new Error('no está la corrida ' + c); })());
const niveles = juntas.flatMap((r) => r.niveles.map((x) => ({ ...x, r }))).filter((x, i, a) => a.findIndex((y) => y.usuarios === x.usuarios) === i).sort((a, b) => a.usuarios - b.usuarios);
const consumo = (k) => juntas.reduce((s, r) => s + (r.consumo?.[k] ?? 0), 0);

const sano = (x) => x.fallas <= 0.01 && x.p95_s <= 10;
const aguanta = (r) => { let m = 0; for (const x of r.niveles) { if (!sano(x)) break; m = x.usuarios; } return m; };
const pico = (r, us, f) => Math.max(0, ...r.muestras.filter((m) => m.usuarios === us).map(f));
const cpu = (r, us) => pico(r, us, (m) => Object.entries(m.contenedores).filter(([k]) => k !== 'k6').reduce((s, [, c]) => s + c.cpu, 0));
const tope = Math.max(...niveles.map((x) => x.p95_s), 10);
const filas = niveles.map((x) => `<tr class="${sano(x) ? '' : 'mal'}"><th scope="row">${x.usuarios}</th><td>${x.preguntas}</td><td>${n(x.fallas * 100)} %</td><td>${n(x.mediana_s)} s</td><td><span class="b" style="width:${(x.p95_s / tope * 90).toFixed(0)}px"></span>${n(x.p95_s)} s</td><td>${n(cpu(x.r, x.usuarios) / 100)} de 2</td><td>${sano(x) ? 'Cumple' : 'No cumple'}</td></tr>`).join('');
const historia = corridas.map((r) => `<tr><td>${fecha(r.inicio)}</td><td><code>${e(r.commit)}</code> ${e(r.arquitectura)}</td><td>${aguanta(r) || 'Ninguno de los probados'}</td><td>${r.niveles.map((x) => `${x.usuarios}: ${n(x.mediana_s)} / ${n(x.p95_s)} s`).join('<br>')}</td><td>USD ${n(r.consumo?.costo_usd ?? 0, 2)}</td></tr>`).join('');
const t = u.texto, total = niveles.reduce((s, x) => s + x.preguntas, 0), rev = niveles.reduce((s, x) => s + x.memoria_revisada, 0), cru = niveles.reduce((s, x) => s + x.cruces, 0);

writeFileSync(join(AQUI, 'informe.html'), `<!DOCTYPE html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Prueba de carga del asistente COLFLUX</title><style>
:root{color-scheme:light dark;--bg:light-dark(#F5F7F3,#121A17);--hoja:light-dark(#FFF,#1A2420);--ink:light-dark(#1F2A26,#E6ECE7);--ink2:light-dark(#4A5751,#AAB7AF);--linea:light-dark(#C9D1CA,#33403A);--azul:light-dark(#2F5A6B,#6FA3B8);--rojo:light-dark(#9A3B32,#E08A80)}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 "Instrument Sans",system-ui,"Segoe UI",sans-serif}
main,header>div{max-width:1040px;margin:auto;padding:0 20px}header{background:#1F3D33;color:#EEF3EF;padding:36px 0}header p{color:#C9D6CF;max-width:70ch}
h1,h2{font-family:Newsreader,Georgia,serif;line-height:1.15;margin:0 0 12px}h1{font-size:38px}h2{font-size:27px;margin-top:40px}p,li{max-width:75ch}
.t{overflow-x:auto;background:var(--hoja);border:1px solid var(--linea);border-radius:6px}table{border-collapse:collapse;width:100%;font-size:15px}th,td{text-align:left;padding:9px 12px;border-bottom:1px solid var(--linea);vertical-align:top}thead th{color:var(--ink2);font-size:14px}
.b{display:inline-block;height:10px;background:var(--azul);border-radius:2px;margin-right:8px}.mal .b{background:var(--rojo)}.mal td:last-child{color:var(--rojo);font-weight:600}.p{color:var(--ink2);font-size:14px}code{overflow-wrap:anywhere}footer{height:48px}
</style></head><body><header><div><h1>Prueba de carga del asistente</h1><p>${e(t.resumen)}</p><p>${fecha(u.inicio)} · Versión <code>${e(u.commit)}</code>, arquitectura ${e(u.arquitectura)}.</p></div></header><main>
<h2>Qué pasó al sumar personas</h2><div class="t"><table><thead><tr><th>Personas a la vez</th><th>Preguntas</th><th>Fallas</th><th>Espera típica</th><th>95 % esperó hasta</th><th>Procesadores</th><th>Meta</th></tr></thead><tbody>${filas}</tbody></table></div>
<p class="p">Meta: máximo 1 % de fallas y 95 % de respuestas en 10 s o menos. La espera se calcula con las respuestas buenas. La prueba terminó porque ${e(u.motivo)}.</p>
<h2>Hallazgos y sugerencias</h2><div class="t"><table><thead><tr><th>Qué vimos</th><th>Evidencia</th><th>Se sugiere</th><th>Quién</th></tr></thead><tbody>${t.hallazgos.map((h) => `<tr><td>${e(h.que)}</td><td>${e(h.evidencia)}</td><td>${e(h.sugerencia)}</td><td>${e(h.quien)}</td></tr>`).join('')}</tbody></table></div>
<h2>Conversaciones mezcladas</h2><p>${cru === 0 ? `En ${rev} conversaciones revisadas, ninguna persona recibió el municipio que correspondía a la conversación de otra.` : `Hubo ${cru} casos en ${rev} conversaciones revisadas.`}</p>
<h2>Historial de versiones</h2><div class="t"><table><thead><tr><th>Fecha</th><th>Versión</th><th>Nivel más alto dentro de la meta</th><th>Personas: espera típica / 95 %</th><th>Costo</th></tr></thead><tbody>${historia}</tbody></table></div>
<h2>Semana del 4 al 8 de enero</h2><p>Propuesta para acordar con el equipo.</p><div class="t"><table><thead><tr><th>Día</th><th>Qué</th><th>Quién</th></tr></thead><tbody>${t.semana.map((s) => `<tr><td>${e(s.dia)}</td><td>${e(s.que)}</td><td>${e(s.quien)}</td></tr>`).join('')}</tbody></table></div>
<h2>Cómo se hizo</h2><ul><li>${total} preguntas de consulta, ${u.duracion_s} s por nivel. Cada persona simulada espera entre 3 y 8 s antes de volver a preguntar.</li><li>Se usó una instancia aparte, con 2 procesadores y 6 GB. Los datos salieron de una copia de la plataforma del 22 de diciembre; colflux.com no recibió consultas.</li><li>El modelo fue Cerebras real: ${n(consumo('entrada'), 0)} tokens de entrada y ${n(consumo('salida'), 0)} de salida, unos USD ${n(consumo('costo_usd'), 2)} con los precios de la línea base, aún por confirmar.</li>${t.limites.map((l) => `<li>${e(l)}</li>`).join('')}</ul>
</main><footer></footer></body></html>`);
console.log(join(AQUI, 'informe.html'));
