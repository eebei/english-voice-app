#!/usr/bin/env node
'use strict';
// Build 315：音声のピット設定。復唱→明示承認→送信→読み戻しの結果。既定は無効。実renderer経由。
const H = require('./tests-fullrenderer-harness.js');
const V = require('./desktop/pit-voice-command.js');
let pass = 0, fail = 0;
const check = (label, ok, detail) => {
  (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + label + (ok || detail === undefined ? '' : '  -> ' + JSON.stringify(detail)));
  ok ? pass++ : fail++;
};

function unit() {
  for (const [text, want] of [['給油を24リットルにして', 'set_fuel:24'], ['燃料 30L追加', 'set_fuel:30'], ['タイヤ交換して', 'tyres_on:'], ['タイヤ交換はなし', 'tyres_off:'], ['給油の設定を解除して', 'clear_fuel:'], ['set fuel to 18 litres', 'set_fuel:18']]) {
    const c = V.parse(text);
    check(`依頼を読む：${text}`, !!c && c.action + ':' + (c.litres || '') === want, c);
  }
  for (const text of ['24リットルで足りる？', '給油は何リットル必要', 'レインタイヤに交換して', 'タイヤの温度はどう', '燃料が24リットル残ってる', '給油を500リットルにして', '給油はなし'])
    check(`依頼にしない：${text}`, V.parse(text) === null, V.parse(text));
  check('他の確認が重なる時の「はい」は承認にしない', V.approval('はい', true) === 'ambiguous' && V.approval('実行して', true) === 'yes' && V.approval('はい', false) === 'yes');
}

async function boot(enabled) {
  const h = H.boot({ chat: () => ({ text: '了解。' }) });
  await h.sleep(300);
  h.enterRace({ race: 'sub:500', cust: 7 });
  h.w.eval(`window.__sent=[];const o=irBridge.send.bind(irBridge);irBridge.send=m=>{window.__sent.push(JSON.parse(m));o(m)};${enabled ? "localStorage.setItem('pw_voice_pit_control','1')" : "localStorage.removeItem('pw_voice_pit_control')"}`);
  const sent = () => JSON.parse(h.w.eval("JSON.stringify(window.__sent.filter(m=>m.cmd==='pit_setting'))"));
  const said = () => h.diag(/\[LunaJP\]/).join('\n');
  const say = async t => { await h.say(t); await h.sleep(200); };
  return { h, sent, said, say };
}

async function e2e() {
  let s = await boot(false);
  await s.say('給油を24リットルにして');
  await s.say('実行して');
  check('既定では何も送らない', s.sent().length === 0 && !/実行していい/.test(s.said()), s.sent());
  s.h.dom.window.close();

  s = await boot(true);
  await s.say('給油を24リットルにして');
  check('まず復唱し、承認前は送らない', /給油を24リットルに設定する。実行していい/.test(s.said()) && s.sent().length === 0, s.said());
  await s.say('はい');
  const m = s.sent()[0];
  check('承認後に、レースと承認を添えて一度だけ送る', s.sent().length === 1 && m.approved === true && m.action === 'set_fuel' && m.litres === 24 && m.race_instance_id === 'sub:500' && m.session_num === 2, s.sent());
  check('送っただけでは確認したと言わない', !/読み戻しを確認した/.test(s.said()), s.said());
  s.h.w.eval(`handlePitSettingResult({command_id:'other',outcome:'confirmed'})`);
  check('別の依頼の結果は使わない', !/読み戻しを確認した/.test(s.said()));
  s.h.w.eval(`handlePitSettingResult({command_id:${JSON.stringify(m.command_id)},outcome:'mismatch'})`);
  await s.h.sleep(100);
  check('読み戻しが合わなければ確認できないと伝える', /確認できない。ブラックボックスを見て/.test(s.said()) && !/読み戻しを確認した/.test(s.said()), s.said());
  await s.say('タイヤ交換して');
  await s.say('やめて');
  check('断れば送らない', s.sent().length === 1, s.sent());
  await s.say('給油の設定を解除して');
  check('解除の依頼も復唱する', /給油なしに設定する。実行していい/.test(s.said()), s.said());
  s.h.set('lastTelemetry', { cust_id: 7, race_instance_id: 'sub:501', session_num: 2 });
  await s.say('実行して');
  check('レースが変わった保留は実行しない', s.sent().length === 1, s.sent());
  s.h.set('lastTelemetry', { cust_id: 7, race_instance_id: 'sub:500', session_num: 2 });
  await s.say('給油を30リットルにして');
  check('次の依頼を復唱する', /給油を30リットルに設定する/.test(s.said()), s.said());
  await s.say('ありがとう、頼りにしてる');
  await s.say('はい');
  check('別の話を挟んだ保留は実行しない', s.sent().length === 1, s.sent());
  s.h.dom.window.close();
}

(async () => {
  unit();
  await e2e();
  console.log(`\n=== b315 pit voice: ${pass} passed, ${fail} failed ===`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
