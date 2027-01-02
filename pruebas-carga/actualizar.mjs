// Pone en la instancia de prueba una versión nueva del motor. No toca el bot publicado.
//   node actualizar.mjs --ver          muestra si Juan subió cambios que aún no se han probado
//   node actualizar.mjs [arquitectura] construye la última versión de la rama y la deja lista
import { execFileSync, spawnSync } from 'node:child_process';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
// El repo es la carpeta que contiene a pruebas-carga/. Se puede cambiar con COLFLUX_REPO.
const REPO = process.env.COLFLUX_REPO || join(dirname(fileURLToPath(import.meta.url)), '..'), RAMA = 'origin/feat/arquitectura-modular';
const git = (...a) => execFileSync('git', ['-C', REPO, ...a], { encoding: 'utf8' }).trim();
const ssh = (cmd, extra = {}) => execFileSync('ssh', ['-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', 'colflux', cmd], { encoding: 'utf8', maxBuffer: 1e8, ...extra });

git('fetch', '--quiet', 'origin');
const nuevo = git('rev-parse', '--short=7', RAMA);
const actual = ssh("docker inspect colflux-carga-api-1 --format '{{.Config.Image}}' | cut -d: -f2").trim();
if (nuevo === actual) { console.log(`SIN CAMBIOS: ya se probó ${actual}`); process.exit(0); }
console.log(`HAY CAMBIOS: ${actual} -> ${nuevo}\n${git('log', '--format=%h %ad %s', '--date=short', `${actual}..${RAMA}`)}\n${git('diff', '--stat', `${actual}`, RAMA, '--', 'app', 'mcp_server', 'requirements.txt').split('\n').slice(-15).join('\n')}`);
if (process.argv.includes('--ver')) process.exit(0);

const arquitectura = process.argv[2] ?? 'un-agente';
if (!/^[a-z-]+$/.test(arquitectura)) throw new Error('arquitectura no válida');
const paquete = execFileSync('git', ['-C', REPO, 'archive', RAMA, 'app', 'mcp_server', 'requirements.txt'], { maxBuffer: 1e8 });
const carpeta = `~/colflux-carga/versiones/${nuevo}`;
ssh(`mkdir -p ${carpeta} && tar -x -C ${carpeta} && cp ~/colflux-bot/Dockerfile ${carpeta}/`, { input: paquete });
const r = spawnSync('ssh', ['-o', 'BatchMode=yes', 'colflux', `set -e; docker build -q -t colflux-bot-api:${nuevo} ${carpeta}; cd ~/colflux-carga; COMMIT=${nuevo} ARQUITECTURA=${arquitectura} docker compose up -d api mcp-backend datos; curl -sf -m 5 --retry 24 --retry-delay 5 --retry-all-errors localhost:18020/health`], { stdio: 'inherit' });
if (r.status) { console.error('No quedó lista. La versión anterior sigue disponible con COMMIT=' + actual); process.exit(1); }
console.log(`\nLista ${nuevo} (${arquitectura}). Sigue: node correr.mjs`);
