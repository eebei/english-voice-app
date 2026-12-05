#!/usr/bin/env node
'use strict';
// 316：harness の server.js 起動失敗で、再実行の前に stderr がファイルへ残ること。使用中portで本当に起動を失敗させる。API は呼ばない。
const fs = require('fs'), path = require('path'), os = require('os'), net = require('net'), { spawn } = require('child_process');
const ROOT = path.join(__dirname, '..');
const src = fs.readFileSync(path.join(__dirname, 'wo019_desktop_runtime.js'), 'utf8');
const fn = (src.match(/function spawnServer\(port, env\) \{[\s\S]*?\n\}/) || [''])[0];
const spawnServer = new Function('spawn', 'path', 'fs', 'require', 'ROOT', '__dirname', 'consoleBuf', fn + ';return spawnServer;')(spawn, path, fs, require, ROOT, __dirname, []);
(async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'pw-start-'));
  const busy = net.createServer(); await new Promise(r => busy.listen(0, r));
  process.env.PITWALL_HARNESS_LOG_DIR = dir;
  let message = '';
  try { (await spawnServer(busy.address().port, {})).kill(); } catch (e) { message = e.message; }
  busy.close();
  const files = fs.readdirSync(dir), saved = files.length === 1 ? fs.readFileSync(path.join(dir, files[0]), 'utf8') : '';
  const ok = /exited early/.test(message) && /EADDRINUSE/.test(saved) && /EADDRINUSE/.test(message) && message.includes(dir);
  console.log((ok ? '✅' : '❌') + ' server起動失敗のstderrを保存し、失敗の文にも載せる');
  if (!ok) console.error({ message: message.slice(0, 800), files, saved: saved.slice(0, 800) });
  fs.rmSync(dir, { recursive: true, force: true });
  process.exit(ok ? 0 : 1);
})();
