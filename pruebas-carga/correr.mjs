// Sube la carga nivel por nivel contra la instancia de prueba y se detiene cuando el bot falla,
// cuando el servidor apps empieza a sufrir o cuando se llega al tope de preguntas.
//   node correr.mjs [--niveles 1,5,10] [--tope 300] [--duracion 45] [--freno 20]
//   node correr.mjs --probar      (comprueba las reglas de parada, sin red)
import { spawn, execFileSync } from 'node:child_process';
import { mkdirSync, readFileSync, writeFileSync, appendFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';

const AQUI = dirname(fileURLToPath(import.meta.url));
const LIMITES = { fallas: 0.05, p95_s: 30, carga1: 20, memLibreMB: 600, vecino_s: 3 };
// USD por token de gpt-oss-120b en Cerebras, los de la línea base. Falta que Juan los confirme.
const PRECIO = { entrada: 0.35e-6, salida: 0.75e-6 };
const SSH = ['-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', 'colflux'];
// k6 corre en el mismo servidor: su SSH solo deja reenviar el puerto del bot publicado.
const pararK6 = () => spawn('ssh', [...SSH, 'docker stop -t 5 colflux-carga-k6'], { stdio: 'ignore' });

export function botFallo(n) {
  if (n.fallas > LIMITES.fallas) return `falló el ${(n.fallas * 100).toFixed(1)} % de las preguntas`;
  if (n.p95_s > LIMITES.p95_s) return `el 95 % tardó hasta ${n.p95_s.toFixed(1)} s`;
  return null;
}
// Tres muestras seguidas: un pico suelto no detiene la prueba.
export function servidorSufre(muestras) {
  const u = muestras.slice(-3);
  if (u.length < 3) return null;
  if (u.every((m) => m.carga1 > LIMITES.carga1)) return `carga de apps sobre ${LIMITES.carga1}`;
  if (u.every((m) => m.memLibreMB < LIMITES.memLibreMB)) return `menos de ${LIMITES.memLibreMB} MB libres`;
  if (u.every((m) => m.vecino_s > LIMITES.vecino_s)) return `las otras páginas de apps tardan más de ${LIMITES.vecino_s} s`;
  return null;
}
export function resumir(m, usuarios) {
  const c = (k) => m[k]?.values?.count ?? 0;
  const e = m.espera_ms?.values ?? {};
  return {
    usuarios, preguntas: c('http_reqs'), fallas: m.fallas?.values?.rate ?? 1,
    mediana_s: (e.med ?? 0) / 1000, p95_s: (e['p(95)'] ?? 0) / 1000, max_s: (e.max ?? 0) / 1000,
    saturado: c('saturado'), error_http: c('error_http'), sin_respuesta: c('sin_respuesta'), vacia: c('vacia'),
    memoria_revisada: c('memoria_revisada'), cruces: c('cruces'),
  };
}

if (process.argv.includes('--probar')) {
  assert.equal(botFallo({ fallas: 0.05, p95_s: 30 }), null);
  assert.match(botFallo({ fallas: 0.06, p95_s: 1 }), /6\.0 %/);
  assert.match(botFallo({ fallas: 0, p95_s: 31 }), /31/);
  const bien = { carga1: 9, memLibreMB: 3000, vecino_s: 0.3 }, mal = { ...bien, carga1: 25 };
  assert.equal(servidorSufre([mal, mal]), null);
  assert.equal(servidorSufre([mal, bien, mal]), null);
  assert.match(servidorSufre([bien, mal, mal, mal]), /carga/);
  assert.equal(resumir({}, 1).fallas, 1); // sin datos cuenta como falla, no como éxito
  console.log('correr.mjs correcto');
  process.exit(0);
}

const arg = (n, d) => { const i = process.argv.indexOf(`--${n}`); return i < 0 ? d : process.argv[i + 1]; };
LIMITES.carga1 = Number(arg('freno', LIMITES.carga1));
assert.ok(LIMITES.carga1 > 0, '--freno debe ser un número');
const niveles = arg('niveles', '1,5,10,20,40,80,120,200').split(',').map(Number);
const tope = Number(arg('tope', 300)), duracion = Number(arg('duracion', 45));
const ssh = (cmd) => execFileSync('ssh', [...SSH, cmd], { encoding: 'utf8', timeout: 40000 }).trim();
const sql = (q) => ssh(`docker exec colflux-carga-db-1 psql -U colflux -d colflux_ia -At -c "${q}"`);
const espera = (ms) => new Promise((r) => setTimeout(r, ms));

// La instancia solo está encendida durante la prueba.
const CONTENEDORES = '$(docker ps -aq --filter name=colflux-carga-)';
ssh(`docker start ${CONTENEDORES} >/dev/null && curl -sf -m 5 --retry 15 --retry-delay 2 --retry-all-errors localhost:18020/health`);
const [commit, arq, hilos] = ssh(`docker inspect colflux-carga-api-1 --format '{{.Config.Image}}' | cut -d: -f2; docker exec colflux-carga-api-1 printenv ARQUITECTURA OMP_NUM_THREADS`).split('\n');
const arquitectura = `${arq}, ${hilos} hilo${hilos === '1' ? '' : 's'} de cálculo`;
const inicio = new Date();
const corrida = `${inicio.toLocaleString('sv-SE').replace(/[-: ]/g, '').slice(0, 12)}-${commit}`;
const carpeta = join(AQUI, 'resultados', corrida);
mkdirSync(carpeta, { recursive: true });

const muestras = [];
let k6 = null, nivelActual = 0, frenado = null;
const vigia = spawn('ssh', [...SSH,
  `while true; do echo "$(cut -d' ' -f1 /proc/loadavg)|$(awk '/MemAvailable/{print int($2/1024)}' /proc/meminfo)|$(docker stats --no-stream --format '{{.Name}}={{.CPUPerc}}={{.MemUsage}}' $(docker ps -q --filter name=colflux-carga) | tr '\\n' ';')"; sleep 2; done`],
{ stdio: ['ignore', 'pipe', 'ignore'] });
let resto = '';
vigia.stdout.on('data', async (d) => {
  const lineas = (resto + d).split('\n'); resto = lineas.pop();
  for (const l of lineas) {
    const [carga1, mem, conts = ''] = l.split('|');
    const t = Date.now();
    // Cualquier respuesta sirve (es 401): mide cuánto tarda Traefik, por donde pasan los otros servicios.
    await fetch('https://bot.ia.willedtech.io/', { signal: AbortSignal.timeout(10000) }).catch(() => {});
    const m = {
      hora: new Date().toISOString(), usuarios: nivelActual, carga1: Number(carga1), memLibreMB: Number(mem), vecino_s: (Date.now() - t) / 1000,
      contenedores: Object.fromEntries(conts.split(';').filter(Boolean).map((c) => { const [n, cpu, ram] = c.split('='); return [n.replace(/^colflux-carga-|-1$/g, ''), { cpu: parseFloat(cpu), ram: ram.split(' / ')[0] }]; })),
    };
    muestras.push(m);
    appendFileSync(join(carpeta, 'maquina.jsonl'), JSON.stringify(m) + '\n');
    const motivo = servidorSufre(muestras);
    if (motivo && k6 && !frenado) { frenado = motivo; pararK6(); }
  }
});
const cerrar = () => { vigia.kill(); if (k6) pararK6(); };
process.on('SIGINT', () => { cerrar(); process.exit(130); });

function nivel(usuarios) {
  return new Promise((listo) => {
    let salida = '';
    k6 = spawn('ssh', [...SSH, `docker run --rm -i --name colflux-carga-k6 --network colflux-carga_default -e USUARIOS=${usuarios} -e DURACION=${duracion}s -e CORRIDA=${corrida} -e URL=http://api:8000 grafana/k6:2.4.0 run --quiet --no-usage-report -`],
    { stdio: ['pipe', 'pipe', 'pipe'] });
    k6.stdin.end(readFileSync(join(AQUI, 'carga.js')));
    k6.stdout.on('data', (d) => { salida += d; });
    k6.stderr.on('data', (d) => appendFileSync(join(carpeta, 'fallas.log'), d));
    k6.on('close', () => { k6 = null; const l = salida.split('\n').find((x) => x.startsWith('RESUMEN ')); listo(resumir(l ? JSON.parse(l.slice(8)) : {}, usuarios)); });
  });
}

const resultado = { corrida, commit, arquitectura, inicio: inicio.toISOString(), duracion_s: duracion, tope, freno: LIMITES.carga1, niveles: [], motivo: 'se completaron los niveles pedidos' };
try {
  ssh('curl -sf -m 5 --retry 5 --retry-all-errors localhost:18020/health');
  await espera(6000); // unas muestras de reposo
  let total = 0;
  for (const u of niveles) {
    // Cada persona hace como mucho una pregunta cada 5 s, más o menos.
    const previstas = Math.ceil(u * duracion / 5);
    if (total + previstas > tope) { resultado.motivo = `tope de ${tope} preguntas`; break; }
    nivelActual = u;
    const n = await nivel(u);
    nivelActual = 0;
    total += n.preguntas;
    resultado.niveles.push(n);
    console.log(`${u} usuarios: ${n.preguntas} preguntas, ${(n.fallas * 100).toFixed(1)} % fallas, mediana ${n.mediana_s.toFixed(1)} s, p95 ${n.p95_s.toFixed(1)} s, saturado ${n.saturado}, cruces ${n.cruces}/${n.memoria_revisada}`);
    const fin = frenado ? `se frenó para cuidar el servidor: ${frenado}` : botFallo(n);
    if (fin) { resultado.motivo = fin; break; }
    await espera(3000);
  }
  const [llamadas, entrada, salida, saturadas] = sql(`select count(*),coalesce(sum(tokens_entrada),0),coalesce(sum(tokens_salida),0),count(*) filter (where saturado) from consumo_llm where usuario like 'carga-${corrida}-%'`).split('|').map(Number);
  resultado.consumo = { llamadas, entrada, salida, costo_usd: entrada * PRECIO.entrada + salida * PRECIO.salida, saturadas };
  resultado.faltantes = JSON.parse(ssh(`docker exec colflux-carga-datos-1 python -c "import urllib.request as u;print(u.urlopen('http://localhost:9000/faltantes').read().decode())"`));
} catch (e) { resultado.motivo = `error de la prueba: ${e.message}`; process.exitCode = 1; } finally {
  resultado.fin = new Date().toISOString();
  writeFileSync(join(carpeta, 'resultado.json'), JSON.stringify(resultado, null, 1));
  cerrar();
  ssh(`docker stop -t 5 ${CONTENEDORES}`);
}
console.log(`Terminó porque ${resultado.motivo}`, JSON.stringify(resultado.consumo ?? {}), `\n${carpeta}`);
process.exit();
