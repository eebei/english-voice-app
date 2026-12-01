#!/usr/bin/env node
'use strict';
// R-B314-16：1回の停止で届くのに停止案が出ず、燃料が持つ周を過ぎてからピット周を話さないこと。
//   実bridge.poll_iracing()の再生（tools/b314-one-stop-replay.py：許可100%・60L・周108秒の合成走行）→ 送信をそのまま実renderer全体へ。
//   「最後の周」は、予備0.5Lを残して終わりまで走れる最後の周（開始燃料と1周の消費から手計算）。
//   1回の停止で本当に入らない距離では、燃料が持つ周の停止案を作らないこと。BOXコールは配信まで（この片方向の再生では発話を確認しない）。
const fs = require('fs'), os = require('os'), path = require('path');
const { execFileSync } = require('child_process');
const H = require('./tests-fullrenderer-harness.js');
let pass = 0, fail = 0;
const ck = (n, ok, d) => { (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + n + (ok ? '' : ' -> ' + JSON.stringify(d === undefined ? null : d).slice(0, 900))); ok ? pass++ : fail++; };
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'b314-one-stop-'));
const CAPACITY_L = 60;
const ONE_STOP = { G330L36: 18, G330T3695: 18, ST_18_P: 6, ST_20_P: 6, FL40: 20, FT4150: 20 };
const TWO_STOPS = { FL41: 20, FT4250: 20 };
const PLAN = /^(initial_strategy_plans|strategy_plan_decision)$/;

async function run(name, voice) {
  const out = path.join(tmp, name + '.json');
  execFileSync('python3', [path.join(__dirname, 'tools', 'b314-one-stop-replay.py'), name, out],
    { stdio: ['ignore', 'ignore', 'inherit'], env: { ...process.env, PITWALL_FIELD_LOG: '0' } });
  const sent = JSON.parse(fs.readFileSync(out, 'utf8'));
  const h = H.boot({});
  await h.sleep(300);
  h.set('selMode', 'race'); h.set('sel', voice); h.set('voiceOn', true); h.set('iracingLive', true); h.set('bridgeConnected', true);
  const first = sent.find(m => m.bridge_process_epoch);
  await h.bridge({ type: 'connected', schema_version: 1, bridge_process_epoch: first.bridge_process_epoch });
  const drain = async () => { for (const a of h.state.audios) { try { a.finish(); } catch (e) {} } await h.sleep(15); };
  const finals = () => h.diag(/UTTERANCE_FINAL/);
  const spoken = []; let seen = 0, lap = null;
  const collect = () => { const f = finals(); for (; seen < f.length; seen++) { const t = f[seen]; const kind = (t.match(/kind=(\S+)/) || [])[1];
    if (/outcome=spoken/.test(t) && PLAN.test(kind || '')) spoken.push({ lap, kind, text: (t.match(/tts_text="([^"]*)"/) || [])[1] || '' }); } };
  for (const m of sent) {
    if (m.type === 'telemetry_live') lap = m.lap;
    const before = finals().length;
    await h.bridge(m);
    if (m.type === 'radio') {
      const isPlan = PLAN.test(m.trigger);
      for (let i = 0; i < (isPlan ? 40 : 4); i++) { await h.sleep(isPlan ? 50 : 10); await drain();
        if (isPlan && finals().slice(before).some(t => /kind=(initial_strategy_plans|strategy_plan_decision) /.test(t) && /outcome=(spoken|dropped|suppressed)/.test(t))) break; }
    }
    collect();
  }
  for (let i = 0; i < 10; i++) { await h.sleep(30); await drain(); } collect();
  const errors = h.state.errors.slice(), chats = h.state.chats.length;
  h.dom.window.close();
  return { sent, spoken, errors, chats };
}
const pitLap = (text, voice) => { const m = voice === 'James' ? text.match(/lap\s+(\d+)/i) : text.match(/(\d+)周目にピット/); return m ? Number(m[1]) : null; };
const setLitres = text => { const m = text.match(/給油設定(\d+)リットル/) || text.match(/set (\d+) lit/i); return m ? Number(m[1]) : null; };

(async () => {
  for (const [name, last] of Object.entries(ONE_STOP)) {
    const r = await run(name, 'LunaJP');
    const named = r.spoken.map(x => ({ ...x, pit: pitLap(x.text, 'LunaJP'), set: setLitres(x.text) }));
    ck(`O1 ${name}：最後の周（${last}周目）より前に、ピット周が話される`, named.some(x => x.pit !== null && x.lap < last), named);
    ck(`O2 ${name}：話されるピット周は全部、燃料が持つ周以内（${last}周目まで）`, named.length > 0 && named.every(x => x.pit !== null && x.pit <= last), named);
    ck(`O3 ${name}：給油設定は許可容量${CAPACITY_L}L以内・端末内の通知・例外なし`, named.every(x => x.set !== null && x.set > 0 && x.set <= CAPACITY_L) && r.chats === 0 && r.errors.length === 0,
      [named, r.chats, r.errors.slice(0, 3)]);
    const plans = r.sent.filter(m => m.type === 'radio' && m.trigger === 'strategy_plan_box_call');
    if (name === 'FL40') ck(`O4 ${name}：実BridgeがBOXコールを配信する`, plans.length === 1, plans.length);
  }
  { const r = await run('G330L36', 'James');
    // 英語の声の事前比較は「あと何周」で話す（決定の通知は周番号を含まない従来の文）。
    const rel = r.spoken.map(x => ({ ...x, in: (x.text.match(/pit in (\d+) laps/i) || [])[1] })).filter(x => x.in !== undefined);
    ck('O5 英語の声でも、最後の周より前に18周目以内のピット（あと何周）を話す', rel.some(x => x.lap < 18 && x.lap + Number(x.in) <= 18 && x.lap + Number(x.in) >= 17), r.spoken);
    ck('O6 基準案より前に入れる周が無い時、英語の声は数値の無い窓の文を話さない', rel.length > 0 && r.spoken.every(x => !/None|Undercut window: pit/.test(x.text)), r.spoken); }
  { const r = await run('FL40', 'James');
    ck('O7 FL40の英語の声も、数値の無い窓の文を話さない', r.spoken.some(x => /Baseline: pit in \d+ laps, set 57 liters\./.test(x.text)) && r.spoken.every(x => !/None|Undercut window: pit/.test(x.text)), r.spoken); }
  { const w = await run('WINDOW', 'James');
    ck('O8 基準案より前に入れる周がある時は、従来どおり窓の周と給油設定を話す', w.spoken.some(x => /Baseline: pit in \d+ laps, set \d+ liters\. Undercut window: pit in \d+ laps and set \d+ liters\. I will call it only after/.test(x.text)), w.spoken); }
  for (const [name, last] of Object.entries(TWO_STOPS)) {
    const r = await run(name, 'LunaJP');
    const box = r.sent.some(m => m.type === 'radio' && m.trigger === 'strategy_plan_box_call');
    const decided = r.sent.filter(m => m.type === 'radio' && m.trigger === 'strategy_plan_decision').length;
    const ran = Math.max(...r.sent.filter(m => m.type === 'telemetry_live').map(m => m.lap));
    ck(`T1 ${name}：1回の停止で入らない距離では、燃料が持つ周（${last}周目）の後まで走らせても、確定の停止案もBOXも出さない`, ran > last && r.spoken.length === 0 && decided === 0 && !box && r.errors.length === 0, { spoken: r.spoken, decided, ran, box, errors: r.errors.slice(0, 3) });
  }
  console.log('\n=== b314 one stop capacity: ' + pass + ' passed, ' + fail + ' failed ===');
  fs.rmSync(tmp, { recursive: true, force: true });
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error('HARNESS_ERROR', e); process.exit(2); });
