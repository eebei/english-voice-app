#!/usr/bin/env node
'use strict';
// R-B314-15：今回のsessionの許可燃料量が取れない時、燃料が尽きる前に「不足」と「ピットインが必要」が話されること（言い方はOwner 11/30のレース用語）。
//   実bridge.poll_iracing()の再生 → 送信をそのまま実renderer全体へ。量・設定値は出さない。推定ピットタイミングは参考周（遅くとも）。
const fs = require('fs'), os = require('os'), path = require('path');
const { execFileSync } = require('child_process');
const H = require('./tests-fullrenderer-harness.js');
let pass = 0, fail = 0;
const ck = (n, ok, d) => { (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + n + (ok ? '' : ' -> ' + JSON.stringify(d === undefined ? null : d).slice(0, 900))); ok ? pass++ : fail++; };
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'b314-fuel-notice-'));
function dump(scn) {
  const out = path.join(tmp, scn + '.json');
  execFileSync('python3', [path.join(__dirname, 'tools', 'b314-fuel-notice-replay.py'), scn, out],
    { stdio: ['ignore', 'pipe', 'inherit'], env: { ...process.env, PITWALL_FIELD_LOG: '0' } });
  return JSON.parse(fs.readFileSync(out, 'utf8'));
}
const isFuel = m => m && m.type === 'radio' && (m.trigger === 'fuel_warning' || m.trigger === 'fuel_strategy_warning');
async function play(sent, voice) {
  const h = H.boot({});
  await h.sleep(300);
  h.set('selMode', 'race'); h.set('sel', voice); h.set('voiceOn', true); h.set('iracingLive', true); h.set('bridgeConnected', true);
  const first = sent.find(m => m.bridge_process_epoch);
  await h.bridge({ type: 'connected', schema_version: 1, bridge_process_epoch: first.bridge_process_epoch });
  const finals = () => h.diag(/UTTERANCE_FINAL/).filter(t => /kind=fuel_(?:strategy_)?warning/.test(t));
  const drain = async () => { for (const a of h.state.audios) { try { a.finish(); } catch (e) {} } await h.sleep(20); };
  const heard = [];
  for (const m of sent) {
    const before = finals().length;
    await h.bridge(m);
    if (!isFuel(m)) { if (m.type === 'radio') await drain(); continue; }
    for (let i = 0; i < 40 && !finals().slice(before).some(t => /outcome=(?:spoken|dropped)/.test(t)); i++) { await h.sleep(100); await drain(); }
    const line = finals().slice(before).find(t => /outcome=spoken/.test(t));
    heard.push({ wire: m, text: line ? (line.match(/tts_text="([^"]*)"/) || [])[1] : null, log: finals().slice(before) });
  }
  const errors = h.state.errors.slice(), chats = h.state.chats.length;
  h.dom.window.close();
  return { heard, errors, chats };
}
const amount = /(?<![\d.])(?:32\.5|32|33)(?![\d.])|給油(?:量|設定)(?:は|を)?\s*\d|\d+\s*リットル(?:足り|不足|入れ|給油)|不足\s*\d/;

(async () => {
  const missing = dump('missing');
  const radios = missing.filter(isFuel);
  ck('N1 実Bridge：許可割合が無い再生で燃料警告が出て、BOXの指示は一度も無い',
    radios.length === 2 && !missing.some(m => m.trigger === 'strategy_plan_box_call'), radios.map(r => r.trigger));
  ck('N2 実Bridgeの配信：量・設定値を持たず、事実通知のまま（実行指示にしない）',
    radios.every(r => r.set_fuel_l === null && r.pit_required === false && r.fact_only === true), radios);
  ck('N3 実Bridgeの配信：1回目は参考周13（予備を残して届く）、2回目はこの周14（予備を残して届かない）',
    radios[0].reference_pit_lap === 13 && radios[0].reference_pit_reachable === true
    && radios[1].reference_pit_lap === 14 && radios[1].reference_pit_reachable === false, radios);

  for (const voice of ['LunaJP', 'Oishi']) {
    const r = await play(missing, voice);
    const t = r.heard.map(x => x.text || '');
    ck(`N4 ${voice}：燃料が尽きる前に「不足」と「ピットインが必要」、推定ピットタイミングは遅くとも13周目の終わり`,
      /不足/.test(t[0]) && /ピットインが必要/.test(t[0]) && /推定ピットタイミングは、遅くとも13周目の終わり/.test(t[0]) && /28\.4リットル/.test(t[0]), r.heard);
    ck(`N5 ${voice}：残り2.3Lでは、この周のピットインと燃料セーブを話す（間に合うタイミングとは言わない）`,
      /不足/.test(t[1]) && /この周でピットインが必要/.test(t[1]) && /燃料セーブ/.test(t[1]) && !/周目の終わり|推定ピットタイミング/.test(t[1]), r.heard);
    ck(`N6 ${voice}：給油量・設定値を言わず、「保留中」で終わらせない。「入庫」「期限」と言わない`, t.every(x => x && !amount.test(x) && !/保留中|入庫|期限|設定量/.test(x) && /給油量は出せない/.test(x)), t);
    ck(`N7 ${voice}：端末内の通知（LLMを呼ばない）・例外なし`, r.chats === 0 && r.errors.length === 0, [r.chats, r.errors.slice(0, 3)]);
  }
  {
    const r = await play(missing, 'Matthias');
    const t = r.heard.map(x => x.text || '');
    ck('N8 Matthias：同じ事実をドイツ語で話す', /Zu wenig Sprit/.test(t[0]) && /Boxenstopp/.test(t[0]) && /Runde 13/.test(t[0])
      && /dieser Runde/.test(t[1]) && !/zurückgehalten/.test(t.join(' ')), r.heard);
  }
  {
    const r = await play(missing, 'James');
    const t = r.heard.map(x => x.text || '');
    ck('N9 英語：同じ事実を話す', /Short to the finish/.test(t[0]) && /no later than the end of lap 13/.test(t[0]) && /pit this lap/.test(t[1]) && !/Execution held/.test(t.join(' ')), r.heard);
  }
  {
    const known = dump('known').filter(isFuel);
    ck('N10 許可容量が分かる時は、参考周の通知を足さない（BOXの判定は従来どおり）',
      known.every(r => !('reference_pit_lap' in r) && !/Short to the finish/.test(r.message)), known);
    const enough = dump('enough').filter(isFuel);
    ck('N11 ゴールまで足りる時は、燃料の不足やピットインの通知を出さない', enough.length === 0 && known.length > 0, enough);
    const held = dump('held').filter(isFuel);
    ck('N12 黒旗などで実行を保留している間は、ピットインの参考周を足さない',
      held.length > 0 && held.every(r => !('reference_pit_lap' in r) && /Execution held/.test(r.message) && /^black_flag_/.test(r.execution_hold)), held);
  }
  console.log('\n=== b314 fuel stop notice: ' + pass + ' passed, ' + fail + ' failed ===');
  fs.rmSync(tmp, { recursive: true, force: true });
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error('HARNESS_ERROR', e); process.exit(2); });
