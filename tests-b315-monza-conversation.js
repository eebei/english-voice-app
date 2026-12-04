#!/usr/bin/env node
'use strict';
// Build 315：Monza実走（12/3）の会話を実renderer経由で再生する。有料API・実音声は使わない。
const H = require('./tests-fullrenderer-harness.js');
let pass = 0, fail = 0;
const check = (label, ok, detail) => {
  (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + label + (ok || detail === undefined ? '' : '  -> ' + JSON.stringify(detail)));
  ok ? pass++ : fail++;
};

async function turn(prior, text) {
  const h = H.boot({ chat: () => ({ text: 'インシデント11、了解。ここからは接触を避けていこう。' }) });
  await h.sleep(300);
  h.enterRace({ track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020' });
  for (const line of prior) h.w.eval(`addMsg('ai',${JSON.stringify(line)})`);
  const before = h.diag(/DISPUTE_/).length;
  await h.say(text);
  await h.sleep(200);
  const out = { dispute: h.diag(/DISPUTE_/).slice(before), chats: h.state.chats.length,
    said: h.diag(/\[LunaJP\]/).join('\n') };
  h.dom.window.close();
  return out;
}

(async () => {
  // #25：インシデント数を述べていない直前発話しか無い所へ、Driverが数を報告した。
  for (const [label, text] of [
    ['実走の言い方', 'ちょっとインシデントが増えちゃったな。今 11 あるよ。インシデント 11。'],
    ['言い換え', 'インシデントもう9だよ'],
  ]) {
    const r = await turn(['接触が続いてる。冷静に。', '前6.2秒。'], text);
    check(`#25 ${label}：報告は訂正にせず、取り消すと言わない`,
      r.dispute.length === 0 && /インシデント11、了解/.test(r.said) && !/取り消す/.test(r.said), { dispute: r.dispute, said: r.said });
    check(`#25 ${label}：発話は会話の返答まで届く`, r.chats === 1, { chats: r.chats });
  }
  // 逆側：Lunaが数を述べた後の言い直しは、今まで通り訂正。
  const c = await turn(['インシデント9。'], 'インシデント11だよ。');
  check('述べた数への言い直しは訂正のまま', c.dispute.some(t => /DISPUTE_DETECTED/.test(t) && /incidents/.test(t)), c.dispute);
  // 逆側：否定を伴えば、Lunaが述べていない軸でも訂正のまま。
  const n = await turn(['前6.2秒。'], '違う、インシデントは11だよ');
  check('否定を伴う指摘は訂正のまま', n.dispute.some(t => /DISPUTE_DETECTED/.test(t)), n.dispute);

  // インシデント点の増加を接触と言い切らない／ベストはタイム→更新→改善量。実bridge messageから実画面の文を作る。
  const h = H.boot({});
  await h.sleep(300);
  h.enterRace({ track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020' });
  const lines = (data) => { const out = new Set(); for (let i = 0; i < 60; i++) out.add(h.w.eval(`oishiRadio(${JSON.stringify(data)},false)`)); return [...out]; };
  for (const [label, data] of [['連続', { delta: 2, recent: 3 }], ['大きい', { delta: 4, recent: 1 }], ['通常', { delta: 2, recent: 1 }]]) {
    const got = lines({ trigger: 'incident', ...data });
    check(`インシデント（${label}）は接触と言い切らない`, got.length > 0 && got.every(t => /インシデント/.test(t) && !/接触/.test(t)), got);
  }
  const best = lines({ trigger: 'personal_best', time: '1:48.086', diff: 0.35 });
  check('ベスト更新はタイム→更新→改善量の順', best.length === 1 && /^1:48\.086。ベスト更新。0\.35アップ。$/.test(best[0]), best);
  h.dom.window.close();

  // #10：予選中の「次の決勝は何分？」に、今のセッションの形式を返さない。
  const q = H.boot({ chat: () => ({ text: '了解。' }) });
  await q.sleep(300);
  q.enterRace({ track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020' });
  q.w.eval(`lastSessionType='Lone Qualify'; lastSessionNum=1; lastWeekendAuthority={session_details:{1:{session_type:'Lone Qualify'},2:{session_type:'Race',session_time:'2700.0000 sec',session_laps_text:'unlimited'}}}`);
  await q.say('次は 決勝 レース 何分のレース かわかる？ 何分のレースなのか？');
  await q.sleep(200);
  const quali = q.diag(/\[LunaJP\]/).join('\n');
  check('#10 予選中の次の決勝の質問は決勝の長さで答える', /決勝は45分/.test(quali) && !/今は周回レース/.test(quali), quali);
  q.dom.window.close();

  // #30：完走後に race_instance_id が空になっても、同じsessionの完走記録で振り返る。
  const f = H.boot({ chat: () => ({ text: 'クラスP5、総合P13。次は進入で欲張らないようにしよう。' }) });
  await f.sleep(300);
  f.enterRace({ race: 'sub:3150', cust: 7, track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020' });
  f.w.eval(`localStorage.setItem('pw_raceHistory',JSON.stringify([{raceRecordId:'r1',race_instance_id:'sub:3150',custId:7,cust_id:7,sessionNum:2,sessionType:'Race',track:'Autodromo Nazionale Monza',car:'Mercedes-AMG GT3 2020',recordedAt:new Date().toISOString(),finishClassPosition:5,totalLaps:21}]))`);
  f.w.eval('currentRaceFinishRecord()');
  f.set('lastTelemetry', { cust_id: 7, race_instance_id: null, session_num: 2 });
  const found = f.w.eval('!!currentRaceFinishRecord()');
  await f.say('のるな の？反省点はある？');
  await f.sleep(300);
  const review = f.diag(/\[LunaJP\]/).join('\n');
  check('#30 完走後の反省相談を、確定結果ごと返す', found && /P5/.test(review) && /欲張らない/.test(review) && f.diag(/TELEMETRY_TRUTH_GATE/).length === 0, { found, review, gate: f.diag(/TELEMETRY_TRUTH_GATE/) });
  f.set('lastTelemetry', { cust_id: 7, race_instance_id: null, session_num: 3 });
  check('別のsessionへは完走記録を持ち越さない', f.w.eval('currentRaceFinishRecord()') === null);
  f.w.eval(`localStorage.setItem('pw_raceHistory',JSON.stringify([{raceRecordId:'r2',race_instance_id:'sub:3150',custId:7,cust_id:7,sessionType:'Race',track:'Autodromo Nazionale Monza',car:'Mercedes-AMG GT3 2020',recordedAt:new Date().toISOString()}]))`);
  f.set('lastTelemetry', { cust_id: 7, race_instance_id: null, session_num: 4 });
  check('session番号の無い記録でも別sessionへは持ち越さない', f.w.eval('currentRaceFinishRecord()') === null);
  // #18：答え直しも失効した時、前の車を聞かれていれば今の前後差を添える。
  f.set('lastTelemetry', { cust_id: 7, race_instance_id: 'sub:3150', session_num: 2, gap_ahead: 1.69, gap_behind: 0.6 });
  f.w.eval(`pushMsg({role:'user',content:'この周でピットインするよ。前の車危ない？'})`);
  f.set('lastTelemetryAt', Date.now());
  const gapNow = f.w.eval('staleRecoveryGapNow()');
  check('#18 聞き直しに今の前後差を添える', gapNow === '今は前1.7秒、後ろ0.6秒。', gapNow);
  f.set('lastTelemetryAt', Date.now() - 20000);
  check('古い値は添えない', f.w.eval('staleRecoveryGapNow()') === '');
  f.set('lastTelemetryAt', Date.now());
  f.w.eval(`pushMsg({role:'user',content:'燃料どう？'})`);
  check('前後の車を聞いていなければ添えない', f.w.eval('staleRecoveryGapNow()') === '');
  f.dom.window.close();

  // インシデント点の通知を読んでいる最中でも、左右の反射は待たされない。優先度はbridgeの表から読む。
  const bridgeSource = require('fs').readFileSync(require('path').join(__dirname, 'irsdk-bridge/bridge.py'), 'utf8');
  const prioOf = k => Number(bridgeSource.slice(bridgeSource.indexOf('PRIORITY = {')).match(new RegExp(`'${k}': *(\\d)`))[1]);
  const r = H.boot({});
  await r.sleep(300);
  r.enterRace({ track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020' });
  r.w.eval(`speak('インシデント。立て直そう。',{prio:${prioOf('incident')},kind:'incident'})`);
  await r.sleep(50);
  const during = r.w.eval('[isSpeaking,currentSpeakItem&&currentSpeakItem.kind]');
  r.w.eval(`speak('左に車。',{prio:${prioOf('side_by_side')},kind:'side_by_side'})`);
  await r.sleep(50);
  const after = r.w.eval('currentSpeakItem&&currentSpeakItem.kind');
  check('インシデント通知の読み上げ中でも左右の反射が割り込む', during[0] === true && during[1] === 'incident' && after === 'side_by_side', { during, after });
  check('安否確認は最優先のまま', prioOf('crash_check') === 0 && prioOf('incident') === 1);
  r.dom.window.close();

  // R-B315-3：Lunaが数値を言った直後でも、本人の言い切りは取り消し扱いにしない（実renderer）。
  for (const prior of ['ベスト更新。1:48.086。', '24周目にピット、給油設定4リットル。']) {
    const t = H.boot({ chat: () => ({ text: '了解。' }) });
    await t.sleep(300);
    t.enterRace({ track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020' });
    t.set('lastTelemetry', { cust_id: 7, race_instance_id: 'sub:2002', session_num: 2, session_type: 'Race' });
    t.w.eval(`addMsg('ai',${JSON.stringify(prior)})`);
    await t.say('いや、もう このレース 諦めよう。リタイアするで 次のレースやろ。');
    await t.sleep(200);
    const said = t.diag(/\[LunaJP\]/).join('\n');
    check(`#4 実画面：直前が「${prior}」でも意思を受け、取り消すと言わない`, /ここまでにしよう/.test(said) && !/取り消す/.test(said) && t.diag(/DISPUTE_/).length === 0, { said, dispute: t.diag(/DISPUTE_/) });
    t.dom.window.close();
  }
  // R-B315-2・4：打ち消し・質問・走りの話は、固定の受理にせず会話へ届く（実renderer）。
  // R-B315-6：タイヤ交換の報告・感想も同じく会話へ。
  for (const line of ['まだリタイアする気はない', 'リタイアするの', 'タイヤを大事にして走るね',
    'タイヤ交換してピット出たよ', 'タイヤ変えてみたけどいい感じ', 'タイヤ交換して良かった', 'タイヤ交換していた分遅れた',
    'タイヤ交換してくれてありがとう', 'レインに替えてみて正解だった', 'タイヤ変えてペース上がった', 'タイヤ交換して出たら前が空いてた']) {
    const t = H.boot({ chat: () => ({ text: 'わかった。' }) });
    await t.sleep(300);
    t.enterRace({ track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020' });
    t.set('lastTelemetry', { cust_id: 7, race_instance_id: 'sub:2002', session_num: 2, session_type: 'Race' });
    await t.say(line);
    await t.sleep(200);
    const said = t.diag(/\[LunaJP\]/).join('\n');
    check(`実画面：${line} は会話へ届く`, t.state.chats.length === 1 && !/ここまでにしよう|ピット設定を変えられない/.test(said), { chats: t.state.chats.length, said });
    t.dom.window.close();
  }

  console.log(`\n=== b315 monza conversation: ${pass} passed, ${fail} failed ===`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
