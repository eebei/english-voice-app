#!/usr/bin/env node
'use strict';
// B314 検査 R-B314-7：本人finishの後の燃料の話。
//   実 sendMsg → 実 local-intent-router → 実 callAPI → 実 server.js(子プロセス・実HTTP) → 実 buildSystem → (偽SDK=保存応答) → 実 speak まで通す。
//   定型で答えるのは保存値の事実確認だけ。改善・理由・方法・評価・次の相談は会話（LLM）へ届き、根拠は保存結果。走行中の燃料の値は送らない。
// 代替: Anthropic SDK（保存応答・外部API0件）、TTS/Audio、WebSocket。未検証: 実LLMの回答の意味・実音声・実走。
const fs = require('fs'), os = require('os'), path = require('path');
const { spawn } = require('child_process');
const H = require('./tests-fullrenderer-harness.js');
const ROOT = __dirname;
let pass = 0, fail = 0;
const ck = (n, ok, d) => { (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + n + (ok ? '' : ' -> ' + JSON.stringify(d === undefined ? null : d).slice(0, 900))); ok ? pass++ : fail++; };

async function withServer(fn) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'b314fin-')); const queue = path.join(dir, 'queue'); fs.mkdirSync(queue);
  const capture = path.join(dir, 'system.jsonl');
  const port = 29000 + Math.floor(Math.random() * 2000);
  const child = spawn(process.execPath, ['-r', path.join(ROOT, 'tests-wo001-anthropic-stream-stub-preload.js'), 'server.js'], { cwd: ROOT, env: { ...process.env, PORT: String(port), ANTHROPIC_API_KEY: 'sk-test-local-stub', DATABASE_URL: '', JWT_SECRET: '', STRIPE_SECRET_KEY: '', WO019_SDK_QUEUE_DIR: queue, WO014_SYSTEM_CAPTURE_FILE: capture } });
  const logs = []; child.stdout.on('data', d => logs.push(String(d))); child.stderr.on('data', d => logs.push(String(d)));
  await new Promise((res, rej) => { const t = setTimeout(() => rej(new Error('server start timeout')), 20000); child.stdout.on('data', d => { if (String(d).includes('is running')) { clearTimeout(t); res(); } }); child.on('exit', c => rej(new Error('server exit ' + c + logs.join('').slice(-1500)))); });
  let seq = 0;
  const api = { url: 'http://127.0.0.1:' + port, logs,
    queueReply: (forUserText, text) => fs.writeFileSync(path.join(queue, String(++seq).padStart(3, '0') + '-r.json'), JSON.stringify({ forUserText, chunks: [text] })),
    system: () => (fs.existsSync(capture) ? fs.readFileSync(capture, 'utf8') : '') };
  try { return await fn(api); } finally { child.kill('SIGTERM'); }
}
const finals = h => h.diag(/UTTERANCE_FINAL/).filter(t => /outcome=spoken/.test(t)).map(t => (t.match(/tts_text="([^"]*)"/) || [])[1]);
async function finishAudio(h, n = 4) { for (let i = 0; i < n; i++) { await h.sleep(60); for (const a of h.state.audios) { try { a.finish(); } catch (e) {} } } }
async function ask(h, text) {
  await finishAudio(h, 2);
  const f0 = finals(h).length, c0 = h.state.chats.length, r0 = h.state.chatResponses.length, l0 = h.diag(/LOCAL_INTENT_ROUTE/).length;
  await h.say(text); await h.sleep(500); await finishAudio(h, 5);
  return { text, spoken: finals(h).slice(f0).join(''), chats: h.state.chats.slice(c0), authority: h.state.chatResponses.slice(r0).map(r => r.authority), route: h.diag(/LOCAL_INTENT_ROUTE/).slice(l0).join(' ') };
}

const RID = 'sub:90368840';
const CONSULT = [
  '今回の燃料戦略、どこを改善すればもっと速くなった？',
  '燃料を節約しながらタイムを落とさない走り方を教えて',
  '給油の量が多すぎたせいで順位を落としたと思う？燃料の話',
  '最後ガス欠しそうで怖かった。次はどうすればいい？',
  '今回のレース、燃料の振り返りして',
  'このレースの燃料どうだった？',
];
const FACTS = ['ゴールの時、燃料どれくらい残ってた？', '平均の燃費はどれくらいだった？', '給油は何リットルだった？'];

(async () => {
  await withServer(async srv => {
    for (const mode of ['race', 'debrief']) {
      const h = H.boot({ root: ROOT, chatForward: srv.url, localStorage: { pw_auth_user: { id: 'u1' }, pw_auth_token: 'tok-u1' }, user: { id: 'u1', isMember: true, displayName: 'T' } });
      await h.sleep(300);
      h.enterRace({ race: RID, track: 'Sebring International Raceway', car: 'Mercedes-AMG GT3 2020' }); h.set('voiceOn', true);
      await h.bridge({ type: 'telemetry_live', lap: 24, fuel: 0.68, cust_id: 7, session_type: 'Race', session_num: 2, track: 'Sebring International Raceway', car_model: 'Mercedes-AMG GT3 2020', on_track: true, on_pit_road: false, race_instance_id: RID,
        fuel_strategy: { avg_fuel_per_lap: 3.78, required_fuel_l: 15.1, margin_l: -14.4, add_fuel_l: 14.4, estimated_crossings_to_finish: 4, fuel_band: 'critical', pit_required: true } });
      await h.bridge({ type: 'session_summary', is_race: true, session_type: 'Race', event_type: 'Race', race_instance_id: RID, session_num: 2, cust_id: 7, track: 'Sebring International Raceway', car_model: 'Mercedes-AMG GT3 2020', checker_fuel_l: 0.68, avg_fuel_per_lap: 3.78, strict_clean_avg_fuel_per_lap: 3.78, strict_clean_laps_sampled: 8, completed_laps: 23, total_laps: 23, pit_events: [{ fuel_added_l: 36.83, entry_lap: 11, exit_lap: 12 }] });
      await finishAudio(h, 6); h.set('selMode', mode);
      for (const [i, q] of CONSULT.entries()) {
        const reply = '相談として受けた回答その' + (i + 1) + '。';
        srv.queueReply(q, reply);
        const before = srv.system().length;
        const r = await ask(h, q);
        // 会話の要求だけを見る（振り返り中の記憶抽出 [DRIVER_INSIGHT] は会話ではない）
        const body = r.chats.find(b => String(((b.messages || []).slice(-1)[0] || {}).content || '') === q) || {};
        ck(mode + ' R7-' + (i + 1) + ' 相談は定型にせず会話へ届き、その回答が話される：' + q,
          !!r.chats.find(b => String(((b.messages || []).slice(-1)[0] || {}).content || '') === q) && !/finish_fuel_review/.test(r.route) && !r.authority.includes('deterministic') && r.spoken.includes(reply), r);
        const system = srv.system().slice(before), live = body.liveData || {};
        ck(mode + ' R7-' + (i + 1) + 'b 根拠は保存結果。走行中の燃料の値と入庫の前提は渡さない',
          body.postFinishReview === true && /fuel_at_finish_l=0\.68/.test(body.profileNote || '') && live.fuel_strategy == null && live.strategy_options == null
          && /fuel_at_finish_l=0\.68/.test(system) && !/15\.1L|-14\.4|14\.4L/.test(system), { post: body.postFinishReview, live: live.fuel_strategy, hit: (system.match(/.{0,60}(15\.1|14\.4).{0,40}/) || [])[0], note: /fuel_at_finish_l=0\.68/.test(system) });
      }
      for (const [i, q] of FACTS.entries()) {
        const r = await ask(h, q);
        ck(mode + ' R7-F' + (i + 1) + ' 保存値の事実確認は定型で即答（LLM要求0）：' + q,
          r.chats.filter(b => String(((b.messages || []).slice(-1)[0] || {}).content || '') === q).length === 0 && /finish_fuel_review/.test(r.route) && /0\.68L/.test(r.spoken) && /3\.78L/.test(r.spoken) && /36\.8L/.test(r.spoken), r);
      }
      const past = await ask(h, '前回のレースの燃料は？');
      ck(mode + ' R7-P 過去レースの質問は今回の保存結果で置き換えない', !/finish_fuel_review/.test(past.route) && !/36\.8L/.test(past.spoken), past);
      ck(mode + ' R7-E 実行中に例外なし', h.state.errors.length === 0, h.state.errors.slice(0, 3));
    }
  });
  console.log('\n=== b314 finish review e2e: ' + pass + ' passed, ' + fail + ' failed ===');
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error('HARNESS_ERROR', e); process.exit(2); });
