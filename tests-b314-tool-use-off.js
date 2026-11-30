#!/usr/bin/env node
'use strict';
// B314 C1（2026-11-30 Owner確定）：Tool Useは315へ延期。314では入口を止める。
//   14問を実renderer → 実server.js(子プロセス・実HTTP) → 保存応答(偽SDK) → 実speakで流し、
//   AIへ道具の定義が渡らないこと、道具の要約を話さないこと、燃料の質問が今の不足を話すことを固定する。
//   外部API 0件。未検証: 実LLM・実音声・実走・費用。
const fs = require('fs'), os = require('os'), path = require('path');
const { spawn } = require('child_process');
const T = require('./pitwall-tools.js');
const E = require('./desktop/tool-evidence.js');
const H = require('./tests-fullrenderer-harness.js');
const ROOT = __dirname;
let pass = 0, fail = 0;
const ck = (n, ok, d) => { (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + n + (ok ? '' : ' -> ' + JSON.stringify(d === undefined ? null : d).slice(0, 900))); ok ? pass++ : fail++; };

// 検査 2026-11-30 の条件：燃料8.0L・実測2.4L/周・S/F通過6回・周内0.5。独立計算：2.4×5.5＋予備0.5−8.0＝5.7、予備を除く不足 5.2L。
const FUEL = ['あと1リットル節約できれば足りる？', '残りで1リットル節約できたら届く？', '3周で1リットル節約したら燃料は足りる？', '1リットルだけ節約できたら間に合う？燃料',
  'if i save 1 litre will we make it', '給油を1リットル少なく入れたら足りる？', 'もしかして燃料足りない？', 'もしもし、燃料どう？', '残り何周走れる燃料？'];
const NO_MARK = ['もし燃費を2.0Lに落とせたら足りるかな', '仮に燃費を2.0Lにしたらゴールまで足りるかな'];
const FIXED = ['23番の車のペースはどう？', '給油設定の案を作って'];
const CHAT = '調子はどう';
const OLD_TOOL_TRIGGERS = ['もし燃費を2.3Lに落とせたらゴールまで足りる？', '燃料が3L足りない場合は届く？', 'what if we save 0.2 litres of fuel', '燃費を2割落とせたらゴールまで届く？', '給油を30L入れたら燃料足りる？'];

{ const all = [...FUEL, ...NO_MARK, ...FIXED, CHAT, ...OLD_TOOL_TRIGGERS];
  ck('S1 どの発話もツールの対象にしない（14問と、停止前に対象だった発話）', all.every(t => E.needsTool(t) === false && T.needsTool(t) === false), all.filter(t => E.needsTool(t) || T.needsTool(t)));
  ck('S2 仮定の相談を異議にしない判定は残る', [...NO_MARK, '燃料を3L足したら届くかな', 'もし燃費を2.0Lに落とせたら足りる？'].every(t => E.isHypothetical(t) === true)
    && ['もしもし、燃料どう？', 'もしかして燃料足りない？', '燃料違うよ'].every(t => E.isHypothetical(t) === false)); }

(async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'b314tooloff-')); const queue = path.join(dir, 'queue'); fs.mkdirSync(queue);
  const capture = path.join(dir, 'system.jsonl'); const port = 37000 + Math.floor(Math.random() * 2000);
  const child = spawn(process.execPath, ['-r', path.join(ROOT, 'tests-wo001-anthropic-stream-stub-preload.js'), 'server.js'], { cwd: ROOT, env: { ...process.env, PORT: String(port), ANTHROPIC_API_KEY: 'sk-test-local-stub', DATABASE_URL: '', JWT_SECRET: '', STRIPE_SECRET_KEY: '', WO019_SDK_QUEUE_DIR: queue, WO014_SYSTEM_CAPTURE_FILE: capture } });
  const logs = []; child.stdout.on('data', d => logs.push(String(d))); child.stderr.on('data', d => logs.push(String(d)));
  try {
    await new Promise((res, rej) => { const t = setTimeout(() => rej(new Error('server start timeout')), 20000); child.stdout.on('data', d => { if (String(d).includes('is running')) { clearTimeout(t); res(); } }); child.on('exit', c => rej(new Error('server exit ' + c + logs.join('').slice(-1500)))); });
    let seq = 0;
    const captured = () => (fs.existsSync(capture) ? fs.readFileSync(capture, 'utf8').split('\n').filter(Boolean).map(l => JSON.parse(l)) : []);
    const h = H.boot({ root: ROOT, chatForward: 'http://127.0.0.1:' + port, localStorage: { pw_auth_user: { id: 'u1' }, pw_auth_token: 'tok-u1' }, user: { id: 'u1', isMember: true, displayName: 'T' } });
    await h.sleep(300);
    const RID = 'sub:90368840';
    h.enterRace({ race: RID, track: 'Sebring International Raceway', car: 'Mercedes-AMG GT3 2020' }); h.set('voiceOn', true);
    await h.bridge({ type: 'session_info', data: { track: 'Sebring International Raceway', player_car_model: 'Mercedes-AMG GT3 2020', player_car_class: 'GT3', physical_tank_capacity_l: 100, session_fuel_limit_ratio: 0.5, effective_fuel_capacity_l: 50, current_session_type: 'Race', current_session_num: 2 } });
    const calc = { avg_fuel_per_lap: 2.4, strict_clean_avg_fuel_per_lap: 2.4, strict_clean_laps_sampled: 5, clean_laps_sampled: 5, measured_laps_sampled: 5, fuel_sample_basis: 'pit_excluded_measured', reserve_l: 0.5, estimated_crossings_to_finish: 6 };
    let tick = 0;
    const send = () => h.live({ fuel_strategy: calc, gap_ahead: 2.4, gap_behind: 3.1, lap: 20, fuel: 8, cust_id: 7, session_type: 'Race', track: 'Sebring International Raceway', car_model: 'Mercedes-AMG GT3 2020', on_track: true, on_pit_road: false, class_pos: 4, last: ++tick % 2 ? 91.0 : 91.4, lap_valid_clean: true,
      competitors: [{ car_idx: 5, car_number: '23', class_pos: 5, gap_s: -2.1, last_lap_s: 92.0, lap: 20, name: 'Real Name' }] }, { race: RID, lap: 20, fuel: 8, calc });
    await send(); await send();
    ck('E0 検査の受信が画面に届いている', h.w.eval('(lastTelemetry&&lastTelemetry.competitors||[]).length') === 1);
    const feed = setInterval(() => { try { send(); } catch (e) {} }, 700);
    async function finishAudio(n = 4) { for (let i = 0; i < n; i++) { await h.sleep(60); for (const a of h.state.audios) { try { a.finish(); } catch (e) {} } } }
    const spoken = () => h.diag(/UTTERANCE_FINAL/).filter(t => /outcome=spoken/.test(t)).map(t => (t.match(/tts_text="([^"]*)"/) || [])[1]);
    // 保存応答は毎回キューに積む（LLMを呼ばない即答では使われず、次の問いの前に消す）。
    const ask = async (text, reply) => { await finishAudio(3);
      for (const f of fs.readdirSync(queue)) fs.unlinkSync(path.join(queue, f));
      if (reply) fs.writeFileSync(path.join(queue, String(++seq).padStart(3, '0') + '-r.json'), JSON.stringify({ forUserText: text, chunks: [reply] }));
      const s0 = spoken().length, c0 = captured().length, b0 = h.state.chats.length, d0 = h.diag(/TOOL_USE|LOCAL_INTENT_ROUTE/).length;
      await h.say(text); await h.sleep(700); await finishAudio(10);
      return { spoken: spoken().slice(s0).join(''), calls: captured().slice(c0), bodies: h.state.chats.slice(b0), diag: h.diag(/TOOL_USE|LOCAL_INTENT_ROUTE/).slice(d0).join(' ') }; };
    const toolFree = x => x.calls.every(c => c.tools.length === 0 && !/ツール結果|tool_result/.test(c.system)) && x.bodies.every(b => !b.toolUse) && !/TOOL_USE/.test(x.diag)
      && !/仮定の燃費|仮定の追加|ゴールで約[\d.]+L(?:残る|足りない)推定/.test(x.spoken);
    const seen = [];
    for (const [i, q] of [...FUEL, ...NO_MARK].entries()) {
      const x = await ask(q, '古い保存応答は使わないはず。'); seen.push(x);
      const short = /5\.2\s*(?:L|リットル)|5\.2 ?lit/i.test(x.spoken) && /足りない|不足|short/i.test(x.spoken);
      ck(`F${i + 1} 端末内の即答で今の不足5.2L・LLM要求0・道具なし：${q}`, short && x.calls.length === 0 && toolFree(x) && !/残る|取り消す/.test(x.spoken), { spoken: x.spoken, n: x.calls.length, diag: x.diag.slice(0, 200) });
    }
    for (const [i, q] of FIXED.entries()) {
      const x = await ask(q, '古い保存応答は使わないはず。'); seen.push(x);
      ck(`G${i + 1} 端末内の定型・LLM要求0・道具なし：${q}`, x.calls.length === 0 && toolFree(x) && x.spoken.length > 0 && !x.spoken.includes('古い保存応答') && !/案は|5L追加|中央値/.test(x.spoken), { spoken: x.spoken, n: x.calls.length, diag: x.diag.slice(0, 200) });
    }
    const chat = await ask(CHAT, 'いいペースだよ。'); seen.push(chat);
    ck('H1 道具の要らない会話はLLMの返答・定義を渡さない・往復1回', chat.calls.length === 1 && toolFree(chat) && chat.spoken.includes('いいペース'), { n: chat.calls.length, spoken: chat.spoken });
    // 停止前に道具へ送っていた発話も、LLMへ行く場合でも定義を渡さない。
    for (const [i, q] of OLD_TOOL_TRIGGERS.entries()) {
      const x = await ask(q, '今の数字で答えるね。'); seen.push(x);
      ck(`I${i + 1} 停止前に対象だった発話にも道具を渡さない：${q}`, toolFree(x) && x.calls.length <= 1 && x.spoken.length > 0, { spoken: x.spoken, n: x.calls.length, tools: x.calls.map(c => c.tools) });
    }
    // 画面側の判定を通らない形（実際の送信本文に道具の指定を足して、serverへ直接送る）でも、server側の入口で止まる。
    await finishAudio(3);
    const body = chat.bodies.at(-1);
    const direct = [];
    for (const text of body ? [...OLD_TOOL_TRIGGERS, ...FIXED, CHAT] : []) {
      for (const f of fs.readdirSync(queue)) fs.unlinkSync(path.join(queue, f));
      fs.writeFileSync(path.join(queue, String(++seq).padStart(3, '0') + '-r.json'), JSON.stringify({ forUserText: text, chunks: ['直接の返答。'] }));
      const c0 = captured().length;
      const res = await fetch('http://127.0.0.1:' + port + '/api/chat', { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: 'Bearer tok-u1' },
        body: JSON.stringify({ ...body, toolUse: true, messages: [...body.messages.slice(0, -1), { role: 'user', content: text }] }) });
      await res.text();
      direct.push({ text, status: res.status, calls: captured().slice(c0).map(c => c.tools), evidence: res.headers.get('x-pitwall-tool-evidence') });
    }
    ck('H2 道具の指定を付けた直接の送信でも、serverは定義を渡さず根拠ヘッダも返さない（停止前に対象だった問いと、LLMへ届く会話）',
      direct.length === 8 && direct.every(d => d.status === 200 && d.calls.every(t => t.length === 0) && !d.evidence) && direct.at(-1).calls.length === 1, direct.map(d => ({ ...d, evidence: !!d.evidence })));
    ck('H3 全体で道具の定義0件・道具の追跡ログ0件・例外なし', captured().every(c => c.tools.length === 0) && !logs.join('').includes('[tool_use]') && h.state.errors.length === 0,
      { errors: h.state.errors.slice(0, 3), log: (logs.join('').match(/\[tool_use\].*/g) || []).slice(0, 3) });
    clearInterval(feed);
  } finally { child.kill('SIGTERM'); }
  console.log('\n=== b314 tool use off: ' + pass + ' passed, ' + fail + ' failed ===');
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error('HARNESS_ERROR', e); process.exit(2); });
