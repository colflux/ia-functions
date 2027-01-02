// Un nivel de carga: USUARIOS personas conversan con el bot durante DURACION.
import http from 'k6/http';
import { sleep } from 'k6';
import { Counter, Rate, Trend } from 'k6/metrics';

const usuarios = Number(__ENV.USUARIOS || 1);
export const options = {
  scenarios: { chat: { executor: 'constant-vus', vus: usuarios, duration: __ENV.DURACION || '45s', gracefulStop: '60s' } },
  summaryTrendStats: ['avg', 'med', 'p(95)', 'max', 'count'],
};

const espera = new Trend('espera_ms');
const fallas = new Rate('fallas');
const cuenta = {
  saturado: new Counter('saturado'), error_http: new Counter('error_http'),
  sin_respuesta: new Counter('sin_respuesta'), vacia: new Counter('vacia'),
};
const memoriaRevisada = new Counter('memoria_revisada');
const cruces = new Counter('cruces');

// Solo consultas. Ninguna registra, sube ni modifica datos.
const SITIOS = [
  { sitio: 105, propio: /guatavita/i, ajeno: /la calera/i },
  { sitio: 158, propio: /la calera/i, ajeno: /guatavita/i },
];
const SUELTAS = [
  '¿cuántos sitios de monitoreo hay?',
  '¿cuál es la última medición de CH4 en el sitio 105?',
  '¿qué quiere decir olor a huevo podrido?',
  '¿qué instituciones hacen parte del proyecto?',
  'mediciones de metano en la vereda Monquetiva en 2024',
  'cuantos sitios ay en caldas',
  '¿qué es un páramo?',
  '¿cuál es la receta del ajiaco?',
];

function preguntar(message) {
  const r = http.post(`${__ENV.URL}/chat`, JSON.stringify({ message, usuario: `carga-${__ENV.CORRIDA}-${usuarios}-${__VU}` }),
    { headers: { 'Content-Type': 'application/json' }, timeout: '60s' });
  let texto = '';
  try { texto = r.json('answer') || ''; } catch (_) { /* se cuenta abajo como error o vacía */ }
  // El bot responde 200 aunque la IA esté saturada: hay que leer el texto.
  const causa = r.status === 0 ? 'sin_respuesta' : r.status !== 200 ? 'error_http'
    : /está saturado/i.test(texto) ? 'saturado' : !texto.trim() ? 'vacia' : null;
  fallas.add(causa !== null);
  if (causa) {
    cuenta[causa].add(1);
    console.error(JSON.stringify({ causa, estado: r.status, message, texto: texto.slice(0, 200), error: r.error }));
  } else espera.add(r.timings.duration);
  sleep(3 + Math.random() * 5);
  return causa ? null : texto;
}

export default function () {
  const caso = SITIOS[__VU % 2];
  if (__ITER === 0) {
    sleep(Math.random() * 5); // que no lleguen todos en el mismo instante
    if (preguntar(`¿dónde queda el sitio ${caso.sitio}?`) !== null) {
      const texto = preguntar('¿y en qué municipio queda?');
      if (texto !== null) {
        memoriaRevisada.add(1);
        if (caso.ajeno.test(texto) && !caso.propio.test(texto)) {
          cruces.add(1);
          console.error(JSON.stringify({ causa: 'cruce', sitio: caso.sitio, texto: texto.slice(0, 200) }));
        }
      }
    }
    return;
  }
  preguntar(SUELTAS[(__VU + __ITER) % SUELTAS.length]);
}

export function handleSummary(data) {
  return { stdout: `RESUMEN ${JSON.stringify(data.metrics)}\n` };
}
