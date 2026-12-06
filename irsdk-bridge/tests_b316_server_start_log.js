#!/usr/bin/env node
'use strict';
// 316：harness の server.js 起動失敗で、再実行の前に stderr がファイルへ残ること。使用中portで本当に起動を失敗させる。API は呼ばない。
const fs = require('fs'), path = require('path'), os = require('os'), net = require('net'), { spawn } = require('child_process');
const ROOT = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(__dirname, 'wo019_desktop_runtime.js'), 'utf8');
const fn = (src.match(/function spawnServer\(port, env\) \{[\s\S]*?\n\}/) || [''])[0];
const retryFn = (src.match(/async function spawnServerWithRetry\(port, env\) \{[\s\S]*?\n\}/) || [''])[0];
const spawnServer = new Function('spawn', 'path', 'fs', 'require', 'ROOT', '__dirname', 'consoleBuf', fn + ';return spawnServer;')(spawn, path, fs, require, ROOT, __dirname, []);
const makeRetry = start => new Function('spawnServer', 'require', retryFn + ';return spawnServerWithRetry;')(start, require);
(async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'pw-start-'));
  const busy = net.createServer();
  await new Promise(r => busy.listen(0, r));
  process.env.PITWALL_HARNESS_LOG_DIR = dir;
  const busyPort = busy.address().port;
  let message = '', child, recovered = false;
  const attempts = [];
  try {
    const server = await makeRetry(async (port, env) => {
      attempts.push(port);
      try { return await spawnServer(port, env); }
      catch (error) { message = error.message; throw error; }
    })(busyPort, {});
    child = server.child;
    const response = await fetch('http://127.0.0.1:' + server.port + '/api/version');
    recovered = attempts.length === 2 && attempts[0] === busyPort
      && attempts[1] === server.port && server.port !== busyPort && response.ok;
  } finally {
    if (child) child.kill();
    busy.close();
  }
  let rejectedWithoutRetry = false, otherAttempts = 0;
  const startupError = new Error('fixture: unrelated startup failure');
  try { await makeRetry(async () => { otherAttempts++; throw startupError; })(busyPort, {}); }
  catch (error) { rejectedWithoutRetry = otherAttempts === 1 && error === startupError; }
  const files = fs.readdirSync(dir), saved = files.length === 1 ? fs.readFileSync(path.join(dir, files[0]), 'utf8') : '';
  const ok = recovered && rejectedWithoutRetry && /exited early/.test(message) && /EADDRINUSE/.test(saved) && /EADDRINUSE/.test(message) && message.includes(dir);
  console.log((ok ? '✅' : '❌') + ' EADDRINUSEだけ別portで1回再試行し、失敗stderrを保存');
  if (!ok) console.error({ recovered, rejectedWithoutRetry, attempts, message: message.slice(0, 800), files, saved: saved.slice(0, 800) });
  fs.rmSync(dir, { recursive: true, force: true });
  process.exit(ok ? 0 : 1);
})().catch(error => { console.error(error); process.exit(1); });
