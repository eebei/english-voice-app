#!/usr/bin/env node
'use strict';
// B314 Owner 2026-11-29：行き詰まった時の返しと、失敗した返答の構造タグ。
//   実sendMsg → 実callAPI → 実server.js(子プロセス・実HTTP) → (偽SDK=保存応答) → 実speak。タグは実diagnosticLogの送信を読む。
//   代替: Anthropic SDK（保存応答・外部API0件）、TTS/Audio、WebSocket。未検証: 実LLMの言い回し・実音声・実走。
const fs = require('fs'), os = require('os'), path = require('path');
const { spawn, spawnSync } = require('child_process');
const H = require('./tests-fullrenderer-harness.js');
const F = require('./desktop/failure-reply.js');
const ROOT = __dirname;
let pass = 0, fail = 0;
const ck = (n, ok, d) => { (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + n + (ok ? '' : ' -> ' + JSON.stringify(d === undefined ? null : d).slice(0, 900))); ok ? pass++ : fail++; };

async function withServer(fn) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'b314dead-')); const queue = path.join(dir, 'queue'); fs.mkdirSync(queue);
  const capture = path.join(dir, 'system.jsonl'); const port = 33000 + Math.floor(Math.random() * 2000);
  const child = spawn(process.execPath, ['-r', path.join(ROOT, 'tests-wo001-anthropic-stream-stub-preload.js'), 'server.js'], { cwd: ROOT, env: { ...process.env, PORT: String(port), ANTHROPIC_API_KEY: 'sk-test-local-stub', DATABASE_URL: '', JWT_SECRET: '', STRIPE_SECRET_KEY: '', WO019_SDK_QUEUE_DIR: queue, WO014_SYSTEM_CAPTURE_FILE: capture } });
  const logs = []; child.stdout.on('data', d => logs.push(String(d))); child.stderr.on('data', d => logs.push(String(d)));
  await new Promise((res, rej) => { const t = setTimeout(() => rej(new Error('server start timeout')), 20000); child.stdout.on('data', d => { if (String(d).includes('is running')) { clearTimeout(t); res(); } }); child.on('exit', c => rej(new Error('server exit ' + c + logs.join('').slice(-1500)))); });
  let seq = 0;
  const api = { url: 'http://127.0.0.1:' + port,
    queueReply: (forUserText, text) => fs.writeFileSync(path.join(queue, String(++seq).padStart(3, '0') + '-r.json'), JSON.stringify({ forUserText, chunks: [text] })),
    captured: () => (fs.existsSync(capture) ? fs.readFileSync(capture, 'utf8').split('\n').filter(Boolean).map(l => JSON.parse(l)) : []) };
  try { return await fn(api); } finally { child.kill('SIGTERM'); }
}
async function finishAudio(h, n = 4) { for (let i = 0; i < n; i++) { await h.sleep(60); for (const a of h.state.audios) { try { a.finish(); } catch (e) {} } } }
const RID = 'sub:90368840';
const spokenAll = h => h.diag(/UTTERANCE_FINAL/).filter(t => /outcome=spoken/.test(t)).map(t => (t.match(/tts_text="([^"]*)"/) || [])[1]);
const tags = (h, tag) => h.diag(new RegExp('^\\[' + tag + '\\] ')).map(t => JSON.parse(t.slice(t.indexOf('] ') + 2)));

(async () => {
  await withServer(async srv => {
    const h = H.boot({ root: ROOT, chatForward: srv.url, localStorage: { pw_auth_user: { id: 'u1' }, pw_auth_token: 'tok-u1' }, user: { id: 'u1', isMember: true, displayName: 'T' } });
    await h.sleep(300);
    h.enterRace({ race: RID, track: 'Sebring International Raceway', car: 'Mercedes-AMG GT3 2020' }); h.set('voiceOn', true);
    let fuel = 40; const send = () => { h.raceSnap({ race: RID, lap: 10, fuel }); h.bridge({ type: 'telemetry_live', lap: 10, fuel, cust_id: 7, session_type: 'Race', session_num: 2, track: 'Sebring International Raceway', car_model: 'Mercedes-AMG GT3 2020', on_track: true, on_pit_road: false, race_instance_id: RID }); };
    send(); const feed = setInterval(() => { fuel -= 0.01; try { send(); } catch (e) {} }, 700);
    const ask = async (text, reply) => {
      await finishAudio(h, 3); if (reply !== undefined) srv.queueReply(text, reply);
      const s0 = spokenAll(h).length, f0 = tags(h, 'FAILURE_REPLY').length, u0 = tags(h, 'FAILURE_FOLLOWUP').length, c0 = srv.captured().length;
      await h.say(text); await h.sleep(500); await finishAudio(h, 8);
      return { spoken: spokenAll(h).slice(s0).join(''), failures: tags(h, 'FAILURE_REPLY').slice(f0), follow: tags(h, 'FAILURE_FOLLOWUP').slice(u0), request: srv.captured().slice(c0).find(c => String(((c.messages || []).slice(-1)[0] || {}).content || '') === text) };
    };
    const ok = await ask('コーナーの入りで気をつけることを一緒に考えて', '入口は少し手前で向きを変えよう。');
    ck('F1 答えられた返答は失敗として記録しない', ok.failures.length === 0 && /入口は少し手前/.test(ok.spoken), ok);
    const q1 = 'ねえ、さっきの感触どう直せばいいかな', q2 = 'じゃあ、ブレーキを少し奥にしてみるのはどうかな';
    const blocked = await ask(q1, 'ボックスはここ。');
    const dead = F.deadEnd('ja');
    ck('F2 返答が検査で使えず代案も無い時は、承認した言い方で返す（謝りの言い方を書き換えない・聞き取りのせいにしない・折り返しを約束しない）',
      blocked.spoken.includes('申し訳ないけど') && blocked.spoken.includes('他の考えはある') && !/聞き取れた|次の計測で言う|確認する/.test(blocked.spoken), { spoken: blocked.spoken, dead });
    const tag = blocked.failures[0] || {};
    ck('F3 失敗の構造タグ：原因・経路・元の質問・race/session・入力ID', tag.cause === 'discarded' && tag.reason === 'truth_gate' && tag.route === 'llm' && tag.question === q1 && tag.race_instance_id === RID && tag.session_num === 2 && !!tag.failure_id && tag.input_id !== null, blocked.failures);
    const next = await ask(q2, 'いいね。まず次の進入だけ奥にして、止まりきれるか見よう。');
    ck('F4 次の考えは直前の失敗に結び付き、会話は元の質問を持ったまま続く',
      next.follow.length === 1 && next.follow[0].failure_id === tag.failure_id && next.follow[0].question === q2 && !!next.request && next.request.messages.some(m => String(m.content) === q1) && next.failures.length === 0 && /止まりきれる/.test(next.spoken), next);
    const refusal = await ask('この縁石の使い方どうかな', 'ごめん、その答えは持ち合わせていないの。');
    ck('F5 返答自体が断りの形なら llm_refusal として記録し、読み上げ項目と結び付ける',
      refusal.failures.length === 1 && refusal.failures[0].cause === 'llm_refusal' && refusal.failures[0].route === 'llm' && !!refusal.failures[0].utterance_id, refusal.failures);
    const t0 = h.state.tts.length;
    await ask('あの合図の意味を教えて', '申し訳ないけど、それは分からないの。申し訳ない。');
    const voiced = h.state.tts.slice(t0).map(x => String((x.init && x.init.body) || '')).join('|');
    ck('F5b 音声へ渡す文：承認した言い方（申し訳ないけど）は書き換えず、単独の「申し訳ない」だけ口調を整える',
      /申し訳ないけど、それは分からないの。/.test(voiced) && /ごめんね。/.test(voiced), voiced.slice(0, 600));
    const transport = await ask('通信の確認をさせて');
    ck('F6 通信の失敗は transport として記録する', transport.failures.some(f => f.cause === 'transport'), transport);
    const muted = await ask('静かにして');
    ck('F7 静かに、には行き詰まりの返しを足さない', !/他の考えはある/.test(muted.spoken) && muted.failures.length === 0, muted);
    const sys = (next.request || {}).system || '';
    ck('F8 LUNAへの指示：行き詰まった時の言い方と元の目的へ戻ること。承認例と矛盾する「申し訳ない」の禁止は入れない',
      /行き詰まった時/.test(sys) && /元の目的と計算に戻って/.test(sys) && !/「申し訳ない」/.test(sys) && /「申し訳ねぇ」/.test(sys), (sys.match(/.{0,60}申し訳.{0,40}/g) || []).slice(0, 4));
    const local = await ask('燃料は足りそう？');
    ck('F11 端末内の回答が根拠不足の時は missing_data として記録する', local.failures.some(f => f.cause === 'missing_data' && f.route === 'local' && /fuel/.test(String(f.reason))), local);
    clearInterval(feed);
    // 解析：実際に出たログから抜き出せる（原因ごと・再生結果・後続の発話）
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'b314log-')), log = path.join(dir, 'OMORAY-bridge-debug-test.log');
    fs.writeFileSync(log, h.diag().map(t => '[19:00:00] ' + t).join('\n') + '\n');
    const py = spawnSync('python3', ['-c', 'import json,sys;sys.path.insert(0,"irsdk-bridge");import analyze_debug_corpus as a;print(json.dumps(a.parse_log(sys.argv[1])["failure_replies"],ensure_ascii=False))', log], { cwd: ROOT, encoding: 'utf8' });
    let rows = []; try { rows = JSON.parse(py.stdout); } catch (e) {}
    const hit = rows.find(r => r.failure_id === tag.failure_id), ref = rows.find(r => r.cause === 'llm_refusal');
    ck('F9 解析が原因・後続の発話・再生結果を抜き出し、同じ失敗を二重に数えない',
      !!hit && hit.followups.length === 1 && !!ref && ['spoken', 'completed'].includes(ref.outcome) && rows.filter(r => r.source === 'text_match' && /持ち合わせていない/.test(r.reply || '')).length === 0, { err: py.stderr.slice(0, 300), rows: rows.map(r => [r.source, r.cause, r.outcome, (r.reply || '').slice(0, 30)]) });
    ck('F10 実行中に例外なし', h.state.errors.length === 0, h.state.errors.slice(0, 3));
  });
  console.log('\n=== b314 failure reply: ' + pass + ' passed, ' + fail + ' failed ===');
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error('HARNESS_ERROR', e); process.exit(2); });
