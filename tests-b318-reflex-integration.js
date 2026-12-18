#!/usr/bin/env node
'use strict';
// 318 統合：補佐CodexのBridge反射パッチ（6秒／2秒、faster_behind の gap_s 丸めなし・prepare_audio、隊列の別車を配送済みにしない）を
// 実 renderer.html に通したときの反証。Bridge(python)・実音声・実機は含まない（Bridge側は irsdk-bridge の試験）。
// 1. 同じ車の再生前確認  2. 別車の通知の保持  3. 左右並走・停止車の優先
const H = require('./tests-fullrenderer-harness.js');
let pass = 0, fail = 0;
const ck = (name, ok, detail) => { if (ok) { pass++; console.log('✅ ' + name); } else { fail++; console.error('❌ ' + name + ' -> ' + JSON.stringify(detail === undefined ? null : detail).slice(0, 700)); } };
async function boot() {
  const h = H.boot({ root: __dirname, localStorage: { pw_auth_user: { id: 'u1' }, pw_auth_token: 'tok' }, user: { id: 'u1', isMember: true, displayName: 'T' }, audioPlay: () => new Promise(() => {}) });
  await h.sleep(300); h.set('selMode', 'race'); h.set('sel', 'LunaJP'); h.set('iracingLive', true); h.set('bridgeConnected', true);
  return h;
}
const json = (h, code) => JSON.parse(h.ev('JSON.stringify(' + code + ')'));
// Bridge（パッチ後）の通知の形：approach_limit_s 6/2、approach_detected_at_ms、approach_source_frame、pack_car_idxs は無い
const mc = (stage, idx, delta, prio, frame) => ({ type: 'radio', trigger: 'multiclass', stage, class_name: 'GTP', delta, count: 1, gap_source: 'sdk_est_time',
  approach_limit_s: stage === 2 ? 2 : 6, approach_detected_at_ms: Date.now(), approach_source_frame: frame || 100,
  target_car_idx: idx, target_car_number: String(idx), shape: 'single', clusters: [1], prio, message: 'x' });
// faster_behind（パッチ後）：gap_s は丸めない、prepare_audio は 7秒以内
const fb = rows => rows.map(([car_idx, gap_s, closing]) => ({ car_idx, class_name: 'GTP', gap_s, prepare_audio: gap_s <= 7, closing }));
const setLive = (h, rows) => h.ev(`lastTelemetry={type:'telemetry_live',faster_behind:${JSON.stringify(fb(rows))}};lastTelemetryAt=Date.now();`);

{
  const tracker = require('./desktop/race-pass').create();
  const rival = (gap, opts = {}) => ({ car_idx: 4, car_number: '4', name: 'Seb', class_pos: 2,
    on_pit: false, track_surface: 3, rel_gap_s: gap, progress_delta: gap / 100, ...opts });
  const data = { race_instance_id: 'test', session_num: 3, bridge_process_epoch: 'e', lap: 2,
    session_type: 'Race', lifecycle_state: 'RACING', on_track: true, on_pit_road: false,
    player_track_surface: 3, class_pos: 2, incidents: 0 };
  const tick = (at, competitors, overrides = {}) => tracker.update({ ...data, competitors, ...overrides }, at);
  tick(1000, [rival(-0.2)]);
  tick(1500, [rival(0.2)]);
  tick(2000, [rival(0.3)]);
  for (let at = 3000; at < 7000; at += 1000) tick(at, [rival(0.35)]);
  const passCue = tick(7000, [rival(0.4)])[0];
  ck('319 0.3秒以上を5秒維持した実パスだけを通知', passCue?.kind === 'pass' && tracker.current(passCue));
  const targetCue = tick(7500, [rival(0.5), rival(-2.6, { car_idx: 10, class_pos: 1 })], { lap: 3 })[0];
  ck('319 次のラインで実測がある同クラス前走車を1回通知', targetCue?.kind === 'target' && targetCue.seconds === 3 && tracker.current(targetCue));
  ck('319 ライン後に車間が変わった場合は古い読み上げを破棄',
    tick(8000, [rival(-3.1, { car_idx: 10, class_pos: 1 })], { lap: 3 }).length === 0 && !tracker.current(targetCue));
  tick(8500, [rival(-0.1)]);
  tick(9000, [rival(0.4, { on_pit: true })]);
  for (let at = 9500; at <= 14500; at += 1000) {
    ck('319 ピット進入と欠測で起きた順位差をパスと見なさない', tick(at, [rival(0.4)]).length === 0);
  }
  tick(15000, [rival(-0.2)]);
  tick(15500, [rival(0.4)]);
  const retake = tick(16000, [rival(-0.2)], { incidents: 2 });
  ck('319 短時間の抜き返しと点数の増加には様子見だけ', retake.length === 1 && retake[0].kind === 'retake');

  function retakeAt(elapsed) {
    const trial = require('./desktop/race-pass').create();
    const update = (at, gap, incidents = 0) =>
      trial.update({ ...data, competitors: [rival(gap)], incidents }, at);
    update(1000, -0.2);
    update(2000, 0.2);
    for (let at = 3000; at < 2000 + elapsed; at += 1000) update(at, 0.2);
    return update(2000 + elapsed, -0.2, 2);
  }
  ck('319 5秒ちょうどの抜き返しは通知', retakeAt(5000).some(event => event.kind === 'retake'));
  ck('319 5秒を1ms超える抜き返しは通知しない', retakeAt(5001).length === 0);
  ck('319 64秒後の抜き返しと点数の増加は通知しない', retakeAt(64000).length === 0);
}

(async () => {
  {
    const h = await boot();
    h.ev(`(() => {
      const realNow = Date.now;
      const live = { race_instance_id: 'pass-repro', session_num: 3, bridge_process_epoch: 'e', lap: 2,
        session_type: 'Race', lifecycle_state: 'RACING', on_track: true, on_pit_road: false,
        player_track_surface: 3, class_pos: 2, incidents: 0 };
      let at = realNow() - 6000;
      try {
        Date.now = () => at;
        for (let n = 0; n <= 6; n++) {
          const gap = n === 0 ? -0.2 : 0.4;
          racePassOnTelemetry({ ...live, competitors: [{ car_idx: 4, car_number: '4', name: 'Seb', class_pos: 2,
            on_pit: false, track_surface: 3, rel_gap_s: gap, progress_delta: gap / 100 }] });
          at += 1000;
        }
      } finally { Date.now = realNow; }
    })()`);
    const q = json(h, '([currentSpeakItem, ...speakQueue].filter(Boolean).map(x=>({kind:x.kind,text:x.text,prio:x.prio})))');
    ck('319 実rendererの発話キューに確認済みパスを低優先度で配送',
      q.some(item => item.kind === 'race_pass' && item.prio === 3 && /ナイスパス/.test(item.text)), q);
    h.dom.window.close();
  }
  // 1. 同じ車の再生前確認：丸めない秒差（1.8734）でも同じ車が同じ距離なら言う。同じ車の秒差が1秒超変わった／同じ車が一覧から消えた／別車だけが接近、では言わない
  {
    const h = await boot();
    h.ev("speak('停止車両。',{prio:0,kind:'x'})"); await h.sleep(100);
    await h.bridge(mc(2, 9, 1.9, 1, 201)); await h.sleep(150);
    const q = json(h, 'speakQueue.map(x=>x.text)');
    ck('I-1a 第2段は「後方2秒以内」、丸めない秒差の小数を読まない', q.length === 1 && /GTP、後方2秒以内/.test(q[0]) && !/\d\.\d/.test(q[0]), q);
    setLive(h, [[9, 1.8734, true]]);
    ck('I-1b 同じ車が同じ距離で接近中なら再生前確認を通る（gap_s丸めなし）', h.ev('speakQueue[0].precheck()') === true);
    setLive(h, [[9, 3.1234, true]]);
    ck('I-1c 同じ車の秒差が1秒超変わったら古い秒数は言わない', h.ev('speakQueue[0].precheck()') === false);
    const h2 = await boot();
    h2.ev("speak('停止車両。',{prio:0,kind:'x'})"); await h2.sleep(100);
    await h2.bridge(mc(2, 9, 1.9, 1, 202)); await h2.sleep(150);
    setLive(h2, [[10, 1.7, true]]);
    ck('I-1d 別の車だけが接近中では、この車の通知を言わない（同じ車で確認）', h2.ev('speakQueue[0].precheck()') === false);
    h.dom.window.close(); h2.dom.window.close();
  }
  // 2. 別車の通知の保持：隊列の別車（10）は、9の配送で消えない。9の第2段は9の第1段とだけ入れ替わる
  {
    const h = await boot();
    h.ev("speak('停止車両。',{prio:0,kind:'x'})"); await h.sleep(100);
    await h.bridge(mc(1, 9, 5.6, 4, 301)); await h.bridge(mc(1, 10, 5.9, 4, 301)); await h.sleep(150);
    let q = json(h, 'speakQueue.map(x=>x.supersedeKey)');
    ck('I-2a 同じ隊列の別車の第1段は、それぞれ待機に残る', q.length === 2 && q.includes('multiclass|GTP|9') && q.includes('multiclass|GTP|10'), q);
    await h.bridge(mc(2, 9, 1.9, 1, 302)); await h.sleep(150);
    q = json(h, 'speakQueue.map(x=>[x.supersedeKey,x.text])');
    ck('I-2b 9の第2段は9の第1段と入れ替わり、10の第1段は残る', q.length === 2 && q.some(([k, t]) => k === 'multiclass|GTP|9' && /後方2秒以内/.test(t)) && q.some(([k, t]) => k === 'multiclass|GTP|10' && /後方6秒以内/.test(t)), q);
    h.dom.window.close();
  }
  // 3. 左右並走・停止車の優先：待機中の上位クラス接近（P1・P4）より、停止車両・左右並走（P0）が先
  {
    const h = await boot();
    h.ev("speak('いま話している。',{prio:4,kind:'x'})"); await h.sleep(100);
    await h.bridge(mc(1, 11, 5.5, 4, 401)); await h.bridge(mc(2, 9, 1.9, 1, 401)); await h.sleep(100);
    await h.bridge({ type: 'radio', trigger: 'stopped_ahead', prio: 0, message: '前方に停止車両。' });
    await h.bridge({ type: 'radio', trigger: 'side_by_side', side: 'left', prio: 0, source_timestamp: Date.now() / 1000, car_left_right: 2, message: 'Car left.' });
    await h.sleep(200);
    const st = json(h, '({cur:currentSpeakItem&&[currentSpeakItem.kind,currentSpeakItem.prio],q:speakQueue.map(x=>[x.kind,x.prio])})');
    const firstMc = st.q.findIndex(([k]) => k === 'multiclass');
    // 観測（317から変更なし・本パッチ由来ではない）：再生開始前のP1（第2段）は、P0の停止車両に割り込まれると待機に戻らず破棄される。
    ck('I-3 停止車両（P0）が再生中、左右並走（P0）は待機中の上位クラス接近より先に並ぶ',
      st.cur && st.cur[0] === 'stopped_ahead' && st.q.length >= 2 && st.q[0][0] === 'side_by_side' && firstMc > 0, st);
    h.dom.window.close();
  }
  console.log(`B318 reflex integration: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
