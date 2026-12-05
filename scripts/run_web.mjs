// Run the dashboard from the repository root using its own installed Next.js.
import { spawn } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseEnv } from 'node:util';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const web = join(root, 'apps', 'web');
const require = createRequire(import.meta.url);
const command = process.argv[2] ?? 'dev';
if (!['local', 'dev', 'build', 'start'].includes(command)) {
  throw new Error('Supported commands: local, dev, build, start');
}

const env = { ...process.env, NEXT_TELEMETRY_DISABLED: '1' };
const envFile = join(root, '.env');
// The dashboard needs only the backend URL; broker/database secrets stay out.
if (command !== 'local' && !env.CORE_API_URL && existsSync(envFile)) {
  const settings = parseEnv(readFileSync(envFile, 'utf8').replace(/^\uFEFF/, ''));
  if (settings.CORE_API_URL) env.CORE_API_URL = settings.CORE_API_URL;
}
if (command !== 'local' && env.CORE_API_URL) {
  const url = new URL(env.CORE_API_URL);
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
    throw new Error('CORE_API_URL must be an HTTP(S) backend URL without credentials, query or fragment');
  }
  env.CORE_API_URL = env.CORE_API_URL.replace(/\/$/, '');
}

let next;
try {
  next = require.resolve('next/dist/bin/next', { paths: [web] });
} catch {
  console.error('Dashboard dependencies are missing. Run: npm --prefix apps/web ci');
  process.exit(1);
}
const python = join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
if (command === 'local' && !existsSync(python)) {
  console.error('Local Python environment is missing. Run: python scripts/run_local.py --install --dev');
  process.exit(1);
}
const child = spawn(command === 'local' ? python : process.execPath,
  command === 'local' ? [join(root, 'scripts', 'run_local.py'), '--dev', ...process.argv.slice(3)] : [next, command, ...process.argv.slice(3)], {
  cwd: command === 'local' ? root : web,
  env,
  stdio: 'inherit',
});
let stopping = false;
function stop(signal) {
  if (stopping || child.exitCode !== null || !child.pid) return;
  stopping = true;
  if (process.platform === 'win32') {
    spawn(join(process.env.SystemRoot ?? 'C:\\Windows', 'System32', 'taskkill.exe'),
      ['/PID', String(child.pid), '/T', '/F'], { stdio: 'ignore', windowsHide: true });
  } else child.kill(signal);
}
process.on('SIGINT', () => stop('SIGINT'));
process.on('SIGTERM', () => stop('SIGTERM'));
child.on('error', () => {
  console.error('Could not start the dashboard process.');
  process.exitCode = 1;
});
child.on('exit', code => { process.exitCode = stopping ? 0 : (code ?? 1); });
