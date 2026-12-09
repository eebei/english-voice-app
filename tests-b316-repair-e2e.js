#!/usr/bin/env node
'use strict';
// 316 差戻し修復：実 renderer.html・実 undercut-forecast.js・実 prompts.js の入口を通す。Bridge(python)・実LLM・実音声・実機は含まない。
const fs = require('fs');
const H = require('./tests-fullrenderer-harness.js');
const F = require('./desktop/field-snapshot.js');
const U = require('./desktop/undercut-forecast.js');
const { buildSystem } = require('./prompts.js');
let pass = 0, fail = 0;
const ck = (name, ok, detail) => { if (ok) { pass++; console.log('✅ ' + name); } else { fail++; console.error('❌ ' + name + ' -> ' + JSON.stringify(detail === undefined ? null : detail).slice(0, 600)); } };

async function boot(opts = {}) {
  const h = H.boot(Object.assign({ root: __dirname, localStorage: { pw_auth_user: { id: 'u1' }, pw_auth_token: 'tok' }, user: { id: 'u1', isMember: true, displayName: 'T' }, audioPlay: () => new Promise(() => {}) }, opts));
  await h.sleep(300); h.set('selMode', 'race'); h.set('sel', 'LunaJP'); h.set('iracingLive', true); h.set('bridgeConnected', true);
  h.ev("globalThis.__sp=[];globalThis.__tr=[];const _s=speak;speak=function(t,o){__sp.push(t);return _s.apply(this,arguments)};const _f=finalizeUtterance;finalizeUtterance=function(i,s,a,r){__tr.push([i.text,s,r||null]);return _f.apply(this,arguments)}");
  return h;
}
const json = (h, code) => JSON.parse(h.ev('JSON.stringify(' + code + ')'));

(async () => {
  // R-316-1 監視車が前にいる
  {
    const src = fs.readFileSync(__dirname + '/tests-u2-undercut-forecast.js', 'utf8');
    const seg = src.slice(src.indexOf('function snap('), src.indexOf('const optById'));
    const { snap, baseInput } = new Function('F', 'var seq=0;' + seg + ';return {snap,baseInput}')(F);
    const tr = U.createTracker();
    const s = snap({ t: 500, cars: [{ i: 0, prog: 5.5, ll: 100 }, { i: 1, prog: 5.47, ll: 100 }, { i: 2, prog: 5.53, ll: 100 }] });
    tr.update(s);
    const u = U.compute(baseInput(tr, s, { own: { fuel_l: 7, fuel_per_lap_l: 3, tank_l: 53, reserve_l: 0.5, lap_time_s: { value: 100, source: 'observed' } }, total_laps: { value: 12, low: 12, high: 12, source: 'assumed' }, options: { rival_ids: [2], extra_pit_laps: [7], fuel_pace_s_per_l_per_lap: 0 } }));
    const rel = Object.fromEntries(u.rivals.map(r => [r.no, r.relation]));
    ck('R1 前の車を監視しても、後ろの車の評価は残る', rel['2'] === 'ahead' && rel['1'] === 'behind' && u.rear_coverage.tracked_behind === 1, rel);
    ck('R1b 前の車は「先に入られて逆転される」相手にしない', u.decision.rival_first_threats.every(t => t.rival_no === '1') && !/2番が先に/.test(String(U.proposal(u, null).text)), U.proposal(u, null));
    const slim = JSON.stringify(U.promptSlim(u));
    ck('C3 最悪の差が前の監視車の時は、後続の値と分けて渡す', u.decision.recommendation.worst_case_rival.relation === 'ahead' && u.decision.recommendation.followers_worst_case_gap_s < u.decision.recommendation.worst_case_gap_s && /後続の脅威ではない/.test(slim), u.decision.recommendation);
  }
  // R-316-2 判定した相手の秒差
  {
    const h = await boot();
    const live = "{competitors:[{car_idx:7,car_number:'12',rel_gap_s:-6.8},{car_idx:8,car_number:'30',rel_gap_s:12.4}]}";
    ck('R2 判定した車の現在の相対秒差だけを取る（向きが合わない・見えない時は無し）',
      h.ev(`judgeTargetGap({kind:'catchup',target_car_idx:7},${live})`) === 6.8 && h.ev(`judgeTargetGap({kind:'defend',target_car_idx:7},${live})`) === null
      && h.ev(`judgeTargetGap({kind:'battle',target_car_idx:99},${live})`) === null && h.ev(`judgeTargetGap({kind:'best_lap'},${live})`) === undefined);
    ck('R2b 車間らしい数を含む句は除き、車番・周あたりは残す',
      h.ev("judgeProseWithoutGap('前の車、3.2。').text") === '' && h.ev("judgeProseWithoutGap('前の車、6.8秒。詰まってる。',6.8).text") === '詰まってる。'
      && h.ev("['後ろの32号車、記録が荒い。','周0.4秒詰めてる。','焦らず一気に行こう。','SR1.8の相手だ。'].every(t=>!judgeProseWithoutGap(t).removed)"));
    const rc = { auxiliary_observations: { gap_ahead: 0.9, gap_behind: 12.4 }, current_facts: { available: false }, freshness: { available: false }, active_plan: { available: false }, calculation_references: { available: false } };
    const line = (kind, extra) => { const t = buildSystem({ character: 'LunaJP', mode: 'race', telemetry: 'live', judgeCall: Object.assign({ kind, gap: 6.8, stage: 2 }, extra), raceContext: rc, raceContextModern: true, liveData: { session_type: 'Race' }, sessionType: 'Race' }); const s = typeof t === 'string' ? t : JSON.stringify(t); const i = s.indexOf('レースイベント（内部'); return s.slice(i, i + 550); };
    ck('R2c 追走／防御のpromptは相手本人の秒差を使い、別の車のauxを使わない', /ギャップ6\.8秒[\s\S]*君は車間の数を言わない[\s\S]*周あたりの詰まりやラップタイム/.test(line('catchup', { target_gap_s: 6.8 })) && /ギャップ6\.8秒/.test(line('defend', { target_gap_s: 6.8 })) && /接近中/.test(line('defend', { target_gap_s: null })), line('catchup', { target_gap_s: 6.8 }));
    const noFig = ['LunaJP', 'Luna'].flatMap(c => ['catchup', 'defend', 'battle', 'danger'].map(kind => buildSystem({ character: c, mode: 'race', telemetry: 'live', judgeCall: { kind, gap: 6.8, target_gap_s: 6.8, stage: 2 }, raceContext: rc, raceContextModern: true, liveData: { session_type: 'Race' }, sessionType: 'Race' }))).map(t => JSON.stringify(t));
    ck('R2e 実prompt：車間を持つ4種類は、日英とも車間の数も数を条件にした言い方もさせない', noFig.every((t, i) => (i < 4 ? /君は車間の数を言わない。[\s\S]*条件や目安にした言い方もしない/ : /Do not say any gap figure, and do not phrase advice around one/).test(t)));
  }
  // R-316-2 実入口：judge_call → 実renderer → chat要求 → 発話
  for (const [label, reply, want, gap = 6.8] of [['相手の秒差を話す', 'SAY: 前の車、6.8秒。', true], ['別の車の秒数', 'SAY: 前の車、0.9秒。', false],
    ['周あたりの詰まり', 'SAY: 前の車、1周で0.4秒ずつ詰まってる。', true],
    ['車間と周あたりの詰まり', 'SAY: 6.8秒、周0.4秒詰めてる。', true],
    ['概数', 'SAY: 前まで約7秒、詰まってる。', true],
    ['閾値', 'SAY: 前の車まで7秒を切った。', true],
    ['ラップタイム', 'SAY: さっきの1分48秒2、いいペース。', true],
    ['英語の別単位', 'SAY: Gap 6.8 seconds, gaining 0.3 seconds a lap.', true],
    ['ラップは秒だけ', 'SAY: ラップは48秒2、前の車、6.8秒。', true],
    ['ペース差', 'SAY: ペースは0.3秒速い。前まで6.8秒。', true],
    ['N秒M', 'SAY: 前の車、6秒8。', true], ['N秒M（対象6.9）', 'SAY: 前まで6秒9。', true, 6.9],
    ['誤ったN秒M（3.4）', 'SAY: 前の車、3秒8。', false, 3.4], ['誤ったN秒M（1.2）', 'SAY: 前の車、1秒9。', false, 1.2],
    ['残り周と秒差', 'SAY: 残り3周2秒差。', false], ['あと2周の秒差', 'SAY: あと2周2秒、前が近い。', false],
    ['この周の秒差', 'SAY: この周3秒まで詰めた。', false], ['タイムは秒差', 'SAY: 前の車とのタイムは2秒。', false], ['残り1周で秒差', 'SAY: 残り1周で2秒差。', false],
    ['1周につき', 'SAY: 1周につき0.4秒詰めてる。', true], ['車間と1周あたり', 'SAY: 前まで6.8秒、1周あたり0.4秒詰めてる。', true],
    ['漢数字の誤った小数', 'SAY: 前の車、三秒八。', false, 3.4],
    ['コンマ（誤）', 'SAY: 前の車、コンマ8秒。', false, 8], ['コンマ（正）', 'SAY: 前の車、コンマ8秒。', true, 0.8], ['0.8秒', 'SAY: 前の車、0.8秒。', true, 0.8],
    ['秒コンマ（誤）', 'SAY: 前の車、3秒コンマ8。', false, 3.4], ['秒、コンマ（誤）', 'SAY: 前の車、3秒、コンマ8。', false, 3.4], ['秒コンマ（正）', 'SAY: 前の車、6秒コンマ8。', true],
    ['毎周コンマ', 'SAY: 前まで6.8秒、毎周コンマ4秒詰めてる。', true], ['周コンマずつ', 'SAY: 前まで6.8秒、周コンマ4ずつ詰めてる。', true], ['N秒Mと毎周コンマ', 'SAY: 前まで6秒8、毎周コンマ4秒詰めてる。', true],
    ['タイムは30秒以上の小数', 'SAY: タイムは48秒2、いいペース。', true], ['秒半ば', 'SAY: 前の車、3秒半ば。', true, 3.4], ['秒半（誤）', 'SAY: 前の車、3秒半。', false], ['点の小数（誤）', 'SAY: 前の車、三点八秒。', false, 3.4],
    ['周3秒（誤）', 'SAY: 周3秒まで詰めた。', false], ['次の周の秒差（誤）', 'SAY: 次の周2秒差。', false],
    ['読点コンマずつ（車間が誤り）', 'SAY: 前の車まで3秒、コンマ4ずつ詰めてる。', false], ['読点コンマずつ（7秒）', 'SAY: 前まで7秒、コンマ4ずつ詰めてる。', true], ['秒Mと読点コンマずつ', 'SAY: 前まで6秒8、コンマ4ずつ詰めてる。', true],
    ['読点なしコンマずつ（誤）', 'SAY: 前の車まで3秒コンマ4ずつ詰めてる。', false], ['秒Mずつ（誤）', 'SAY: 前の車まで3秒4ずつ詰めてる。', false], ['コンマ毎周（誤）', 'SAY: 前の車まで3秒、コンマ4毎周詰めてる。', false],
    ['コンマ二桁ずつ（誤）', 'SAY: 前の車まで3秒、コンマ45ずつ詰めてる。', false], ['漢数字コンマずつ（誤）', 'SAY: 前の車まで三秒、コンマ四ずつ詰めてる。', false],
    ['誤った閾値', 'SAY: 6秒を切った。', false],
    ['誤った秒台', 'SAY: 前まで八秒台。', false]]) {
    const h = await boot({ chat: async () => ({ text: JSON.stringify({ content: [{ type: "text", text: reply }] }) }) });
    const s = h.raceSnap({ race: 'sub:j', driver: 7, session: 2, lap: 5, fuel: 30, frame: 101 });
    await h.bridge({ type: 'telemetry_live', lap: 5, laps_total: 20, fuel: 30, session_type: 'Race', on_track: true, on_pit_road: false, competitors: [{ car_idx: 7, car_number: '12', gap_s: -gap, rel_gap_s: -gap }], race_instance_id: s.race_instance_id, session_num: s.session_num, bridge_process_epoch: s.bridge_process_epoch, canonical_snapshot_id: s.snapshot_id, canonical_snapshot_sequence: s.snapshot_sequence, source_frame_sequence: s.source_frame.sequence });
    h.ev('__sp.length=0');
    await h.bridge({ type: 'judge_call', kind: 'catchup', stage: 2, gap, target_car_idx: 7, car_number: '12', confident: true, message: 'x' });
    await h.sleep(500);
    const body = h.state.chats[h.state.chats.length - 1], said = json(h, '__sp').join(' ');
    const luna = reply.slice(5), changed = h.ev(`judgeProseWithoutGap(${JSON.stringify(luna)}).removed`);
    const head = '前' + gap.toFixed(1) + '秒。';
    ck('R2d judge_callの実入口：' + label, body && body.judgeCall.target_gap_s === gap && said.startsWith(head) && (changed ? !h.ev(`judgeHasGapNumber(${JSON.stringify(said.slice(head.length))})`) : want && said === head + luna), { sent: body && body.judgeCall, said });
  }
  // 316追加：車間はアプリが再生直前の値で読み、Lunaの数は出さない（実renderer入口→TTS要求）
  const gapRun = async (reply, { kind = 'catchup', rel = -6.8, later, number = '12', behindFlag, wait = 700, character = 'LunaJP', hold, tts, extra } = {}) => {
    let h;
    h = await boot({ tts: tts ? async (url, init, state, resp) => { await tts(h, send); return resp(200, { 'content-type': 'application/json' }, JSON.stringify({ audioContent: 'AAAA' })); } : undefined, chat: async () => { if (later) await later(h, send); return { text: JSON.stringify({ content: [{ type: 'text', text: reply }] }) }; } });
    h.set('sel', character);
    const s = h.raceSnap({ race: 'sub:j', driver: 7, session: 2, lap: 5, fuel: 30, frame: 101 });
    const send = async (competitors) => h.bridge({ type: 'telemetry_live', lap: 5, laps_total: 20, fuel: 30, session_type: 'Race', on_track: true, on_pit_road: false, competitors, race_instance_id: s.race_instance_id, session_num: s.session_num, bridge_process_epoch: s.bridge_process_epoch, canonical_snapshot_id: s.snapshot_id, canonical_snapshot_sequence: s.snapshot_sequence, source_frame_sequence: s.source_frame.sequence });
    await send([{ car_idx: 7, car_number: number, gap_s: rel, rel_gap_s: rel }]);
    h.ev('__sp.length=0');
    if (hold) h.ev('isSpeaking=true');
    await h.bridge({ type: 'judge_call', kind, stage: 2, gap: Math.abs(rel), behind: behindFlag, reason: 'SR1.8', target_car_idx: 7, car_number: '12', confident: true, message: 'x', ...extra });
    await h.sleep(wait);
    if (hold) { await hold(h, send); h.ev('isSpeaking=false;draining=false;drainQueue()'); await h.sleep(wait); }
    return { h, said: json(h, '__sp').join(' | ') };
  };
  const ttsText = (h) => json(h, '__tts').join(' | ');
  for (const [label, reply, opts, want] of [
    ['単位なしの誤った数', 'SAY: 前の車、3.2。', {}, '前6.8秒。詰まってきてる。'],
    ['数を含む文は文ごと除いて傾向を添える', 'SAY: 前の車、3.2、詰まってる。', {}, '前6.8秒。詰まってきてる。'],
    ['漢数字', 'SAY: 三点二、詰まってる。', {}, '前6.8秒。詰まってきてる。'],
    ['秒で詰め', 'SAY: 前の車、3秒2で詰めてきてる。', {}, '前6.8秒。詰まってきてる。'],
    ['読み上げだけの文と別の助言', 'SAY: 差は6.8。焦るな。', {}, '前6.8秒。焦るな。'],
    ['値の違う読み上げが前提なら助言も読まない', 'SAY: 前の車まで1秒。仕掛けろ。', {}, '前6.8秒。詰まってきてる。'],
    ...['Go for it. At 1 second, not now.', 'Attack. 1 second is the trigger.', '仕掛けろ。1秒がスイッチだ。', '行け。1秒の話だ、今じゃない。', '仕掛けていい。目印は1秒、まだ先。', '目標は1秒差。仕掛けるのはそこから。', '前の車、6.8秒。切ったら仕掛けろ。']
      .map(t => ['読み上げ以外の数があればLunaの文は読まない：' + t, 'SAY: ' + t, { character: /[ぁ-んァ-ヶ一-龠]/.test(t) ? 'LunaJP' : 'Luna' }, /[ぁ-んァ-ヶ一-龠]/.test(t) ? '前6.8秒。詰まってきてる。' : "6.8 seconds ahead. You're closing in."]),
    ...['あと10分、集中していこう。', 'Ten minutes to go, hold your line.']
      .map(t => ['残り時間の分は助言のまま：' + t, 'SAY: ' + t, { character: /[ぁ-んァ-ヶ一-龠]/.test(t) ? 'LunaJP' : 'Luna' }, (/[ぁ-んァ-ヶ一-龠]/.test(t) ? '前6.8秒。' : '6.8 seconds ahead. ') + t]),
    ['条件つきの指示は文ごと除く', 'SAY: 仕掛けろ、1秒切ったら。', {}, '前6.8秒。詰まってきてる。'],
    ['後方', 'SAY: 後ろ、6.8。ラインを守ろう。', { kind: 'defend', rel: 6.8 }, '後ろ6.8秒。ラインを守ろう。'],
    ['battle', 'SAY: 3.2だ。', { kind: 'battle', rel: 0.6 }, '後ろ0.6秒。後ろが迫ってる。'],
    ['danger', 'SAY: 前の車、6.8。記録が荒い。', { kind: 'danger', behindFlag: false }, '前6.8秒。記録が荒い。'],
    ['英語の数詞', 'SAY: Car ahead, three point two, keep pushing.', { character: 'Luna' }, "6.8 seconds ahead. You're closing in."],
    ['独語の数詞', 'SAY: Vorne drei Komma zwei, du kommst näher.', { character: 'Matthias' }, 'Vorne 6,8 Sekunden. Du kommst näher.'],
    ['向きが逆なら数を言わない', 'SAY: 前の車、3.2、詰まってる。', { rel: 6.8 }, '詰まってきてる。'],
    ['車が替わったら数を言わない', 'SAY: 前の車、3.2、詰まってる。', { number: '99' }, '詰まってきてる。'],
    ['車が消えたら数を言わない', 'SAY: 前の車、3.2、詰まってる。', { later: async (h, send) => send([]) }, '詰まってきてる。'],
    ['応答までに動いた値で読む', 'SAY: 前の車、6.8秒。焦るな。', { later: async (h, send) => send([{ car_idx: 7, car_number: '12', gap_s: -5.9, rel_gap_s: -5.9 }]) }, '前5.9秒。焦るな。'],
    ['古いテレメトリは数を言わない', 'SAY: 前の車、3.2、詰まってる。', { later: async (h) => h.ev('lastTelemetryAt=Date.now()-4000') }, '詰まってきてる。'],
    ['数のない返答にも車間を付ける', 'SAY: 詰まってきてる、焦るな。', {}, '前6.8秒。詰まってきてる、焦るな。'],
    // R-316H-1／2：検査室の負例。条件や限定の付いた数は、助言ごと読まない
    ...['仕掛けろ、ただし1秒以内だけだ。', '仕掛けていい、差が1秒未満の時だけ。', '1秒以内の時は、抑えろ。', '1秒切ってから、仕掛けろ。', '仕掛けるのは、1秒切ってから。', '勝負、あと3秒詰めてから。', 'Attack, but only under 1 second.', "Don't attack, not before it's under 1 second.",
      '仕掛けろ。ただし1秒以内だけだ。', '1秒切ってからだ。仕掛けろ。', 'Attack. Only under one second.', '前の車まで三てん二。', '車間は3分。', '車間は三分。']
      .map(t => ['条件・限定と未照合の数：' + t, 'SAY: ' + t, { character: /[ぁ-んァ-ヶ一-龠]/.test(t) ? 'LunaJP' : 'Luna' }, /[ぁ-んァ-ヶ一-龠]/.test(t) ? '前6.8秒。詰まってきてる。' : "6.8 seconds ahead. You're closing in."]),
    ['後方の条件', 'SAY: ブロックしろ、1秒を切った場合。', { kind: 'defend', rel: 6.8 }, '後ろ6.8秒。詰められてきてる。'],
    ...['車間は今3分', '差は今3分', '車間、3分', '前との差、3分', '前の車は今3分', '車間は3分半。', '車間は今三分。', '今3分。仕掛けろ。', '前と3分。', '前あと3分。', '差は残り3分。', '前まであと3分。', 'He is a minute and a half ahead.', 'The gap is half a minute.',
      '次の車まであと3分', 'あの車まであと3分、いける', 'ターゲットまであと3分', 'ライバルとは残り3分', '前は残り3分', '後ろの車は残り3分', '車間は、残り3分', '3番手の車まであと3分', '車はあと3分', 'リーダーまで残り3分', 'トップは残り3分', '佐藤まで残り3分', 'Three more minutes to the car ahead', 'Noch drei Minuten bis zum Vordermann', 'Car ahead, three more minutes.', 'Three minutes left to the leader.', 'Three more minutes to P2.', 'Car ahead, three minutes', "He's three minutes up the road", "He's a minute up the road.", 'Gap, 3 minutes. Attack.', 'Abstand drei Minuten.', '差は残り3秒。', 'Three minutes. Go.']
      .map(t => ['分単位の車間は読まない：' + t, 'SAY: ' + t, { character: /[ぁ-んァ-ヶ一-龠]/.test(t) ? 'LunaJP' : /Abstand|Noch/.test(t) ? 'Matthias' : 'Luna' }, /[ぁ-んァ-ヶ一-龠]/.test(t) ? '前6.8秒。詰まってきてる。' : /Abstand|Noch/.test(t) ? 'Vorne 6,8 Sekunden. Du kommst näher.' : "6.8 seconds ahead. You're closing in."]),
    // 分を含む返答は、全体が残り時間通知の許可形の時だけ読む（下の2つの表が許可形の例と落とす例）
    ...['残り5分。', '残り時間3分。', '残り時間はあと5分。', 'あと3分。', 'レース残り5分。', 'ゴールまで残り5分、集中。', 'フィニッシュまで残り5分、集中。', '終わりまであと3分。', 'ラスト5分、集中していこう。', '最後の5分、丁寧に。', '残り十分、落ち着いて。', '残り5分。集中していこう。', '残り５分、焦るな。',
      'Five minutes left.', '3 minutes left.', '5 more minutes, stay tidy.', 'One minute to go, stay focused.', 'Last five minutes, keep it clean.', 'Time remaining: 10 minutes.',
      'Noch fünf Minuten.', 'Noch fünf Minuten, bleib dran.', 'Die letzten fünf Minuten, volle Konzentration.', 'Zehn Minuten noch.']
      .map(t => { const de = /Noch|noch|letzten/.test(t), ja = /[ぁ-んァ-ヶ一-龠]/.test(t); return ['許可形の残り時間は読む：' + t, 'SAY: ' + t, { character: ja ? 'LunaJP' : de ? 'Matthias' : 'Luna' }, (ja ? '前6.8秒。' : de ? 'Vorne 6,8 Sekunden. ' : '6.8 seconds ahead. ') + t]; }),
    ...['車間なら、あと3分', '差はね、残り3分', '相手は最後の3分', 'He is another three minutes', 'Der Vordermann ist noch drei Minuten weg',
      '残り5分。車間なら詰まる', '残り5分になったら仕掛けろ', 'あと10分、前の車を追おう', '車間は、あと3分。', '前の車。残り3分。', '残り3分。前の車。', '残り3分、いける。', '残り3分なら仕掛けろ', '残り3分？', 'あと3分で追いつく', '前まで数分。', '何分も離れてる。', '車間は3分48秒。', '車間は3分4秒だ。', '前は三分半。', '差はあと十分。', 'さんぷん差。', 'さっきの1分48秒2、いいペース。', '5分耐えれば終わりよ。', '残り10分、前を追おう。', '差はいい感じ、残り5分。',
      'Five minutes left, then attack', 'Gap is a few minutes.', 'Three min to him.', 'Gap 3:00.', 'Hold your line, five minutes left.', 'Car behind, ten minutes to go.', 'Push for the last five minutes.', 'Give it a minute.', 'Five minutes left. Car ahead.',
      'Noch drei Minuten, dann Angriff.', 'Er ist noch drei Minuten weg.', 'Abstand: noch drei Minuten.', 'Dreiminutenabstand.']
      .map(t => { const de = /Noch|noch|Abstand|minuten/.test(t), ja = /[ぁ-んァ-ヶ一-龠]/.test(t); return ['許可形でない分の返答は読まない：' + t, 'SAY: ' + t, { character: ja ? 'LunaJP' : de ? 'Matthias' : 'Luna' }, ja ? '前6.8秒。詰まってきてる。' : de ? 'Vorne 6,8 Sekunden. Du kommst näher.' : "6.8 seconds ahead. You're closing in."]; }),
    ...['自分の走りに集中。', '十分いける。', 'もう十分、落ち着いて。', '車間は十分、焦るな。', '気分よくいこう。', '勝負は五分五分、丁寧に。', '半分は来た、焦るな。', 'Mind the exit.', 'Minimum risk here.']
      .map(t => { const ja = /[ぁ-んァ-ヶ一-龠]/.test(t); return ['分でない数なし助言は残る：' + t, 'SAY: ' + t, { character: ja ? 'LunaJP' : 'Luna' }, (ja ? '前6.8秒。' : '6.8 seconds ahead. ') + t]; }),
    ['分の車間と別の文', 'SAY: 車間は3分。いける。', {}, '前6.8秒。詰まってきてる。'],
  ]) {
    const r = await gapRun(reply, opts);
    const spoken = r.h.state.tts.map(x => { const b = JSON.parse(x.init.body); return b.text || b.input?.text || JSON.stringify(b); });
    ck('R11 車間はアプリが組み立てる（TTS要求の本文）：' + label, spoken.length === 1 && spoken[0] === want, { said: r.said, spoken, want });
  }
  {
    const h = await boot();
    const leak = ['前の車、3.2。', '前まで半秒。', '差は二。', 'コンマ8。', '前まで八秒台。', 'The car 3 seconds behind.', 'The car three seconds behind.', 'half a second', 'a quarter of a second', 'two tenths', 'gap one', 'anderthalb Sekunden', 'dreikommazwei', 'eine halbe Sekunde', 'Runde 3 Sekunden', '車間3分の1秒', '3.2周', 'car 3.2', '前の車まで三てん二。', '車間は3分。', '車間は三分。', 'gap is three minutes', '車間なら、あと3分', '5分耐えれば終わりよ。', 'Hold your line, five minutes left.', 'さっきの1分48秒2、いいペース。', '車間は3分48秒。', '前まであと3分。', '差は3分。', 'a couple of seconds'];
    const keep = ['後ろの32号車、記録が荒い。', '残り3周。', '残り10分。', '残り時間はあと5分。', '3 minutes left.', 'あと10分、集中していこう。', 'Ten minutes to go, hold your line.', '終わりまであと3分。', 'もう十分、差は十分。', '周0.4秒詰めてる。', '焦らず一気に行こう。', 'もう十分、落ち着いて。', 'Gaining 0.3 seconds a lap, nice one.', 'Watch turn 1.', 'SR1.8の相手だ。'];
    const bad = [...leak.filter(t => !h.ev(`judgeHasGapNumber(${JSON.stringify(t)})`)), ...keep.filter(t => h.ev(`judgeHasGapNumber(${JSON.stringify(t)})`))];
    ck('C4 車間らしい数の判定表（漏れと誤除去）', bad.length === 0, bad);
  }
  {
    const texts = h => h.state.tts.map(x => { const b = JSON.parse(x.init.body); return b.text || b.input?.text; });
    const car = v => [{ car_idx: 7, car_number: '12', gap_s: v, rel_gap_s: v }];
    let r = await gapRun('SAY: 前の車、3.2、詰まってる。', { hold: async (h, send) => send(car(-5.4)) });
    ck('R12 待ち行列の後は再生直前の値で組み立てる', texts(r.h).join('|') === '前5.4秒。詰まってきてる。', texts(r.h));
    r = await gapRun('SAY: 前の車、3.2、詰まってる。', { hold: async (h, send) => send([]) });
    ck('R12b 待ち行列の後に値が無ければ数を言わない', texts(r.h).join('|') === '詰まってきてる。', texts(r.h));
    r = await gapRun('SAY: 前の車、3.2、詰まってる。', { tts: async (h, send) => send(car(-12)) });
    const done = json(r.h, '__tr');
    ck('R12c 音声取得中に値が大きく変われば、古い車間は再生しない', done.some(x => x[1] === 'dropped') && !done.some(x => x[1] === 'spoken'), done);
  }
  {
    const r = await gapRun('SAY: ベスト更新、1分48秒2。', { kind: 'best_lap', extra: { best_kind: 'session', time: 108.2 } });
    ck('R11d 車間を持たないjudge種類の分は変えない', /1分48/.test(r.said) && !/前6\.8秒/.test(r.said), r.said);
  }
  {
    const r = await gapRun('NO_CALL', {});
    ck('R11b NO_CALLは無音', r.said === '', r.said);
  }
  {
    const h = await boot();
    const table = [['前の車、6秒8。', '前の車、6.8秒。'], ['三秒八', '3.8秒'], ['3点8秒', '3.8秒'], ['三点八秒', '3.8秒'], ['3秒コンマ8', '3.8秒'], ['3秒、コンマ8。', '3.8秒。'], ['コンマ8秒', '0.8秒'], ['毎周コンマ4秒', '毎周0.4秒'], ['周コンマ4ずつ', '周0.4秒ずつ'], ['1分48秒2', '1分48.2秒'], ['残り3周2秒差', '残り3周2秒差'], ['6.8秒、コンマ4秒', '6.8秒、0.4秒'], ['2秒3周', '2秒3周'], ['3秒、コンマ4ずつ詰め', '3秒、0.4秒ずつ詰め'], ['3秒コンマ45ずつ', '3秒0.45秒ずつ'], ['3秒、コンマ4詰めた', '3秒、0.4秒詰めた'], ['3秒4ずつ', '3秒4ずつ'], ['3秒、コンマ4毎周', '3秒、0.4秒毎周'], ['6秒コンマ8、詰めてる', '6.8秒、詰めてる']];
    const bad = table.filter(([i, o]) => h.ev(`normalizeSpokenSeconds(${JSON.stringify(i)})`) !== o).map(([i]) => [i, h.ev(`normalizeSpokenSeconds(${JSON.stringify(i)})`)]);
    ck('C1c 秒数の正規化（単体の表）', bad.length === 0, bad);
  }
  // R-316-3 停止車両の距離換算
  for (const [label, delta, want] of [['SDK欠落', null, null], ['SDK=1.3', 1.3, '1.3秒']]) {
    const h = await boot(), now = Date.now() / 1000;
    await h.bridge({ type: 'radio', trigger: 'yellow_flag', flag_timestamp: now - 10, source_timestamp: now, session_time: 100, prio: 0, message: 'Yellow.' });
    await h.sleep(100); h.ev('__sp.length=0');
    await h.bridge({ type: 'radio', trigger: 'stopped_ahead', delta, distance: 4.2, car_idx: 5, car_number: '5', gap_source: delta === null ? null : 'sdk_est_time', source_timestamp: now, stopped_timestamp: now - 3, session_time: 101, prio: 0, message: 'Stopped car ahead.' });
    await h.sleep(200);
    const said = json(h, '__sp').join(' ');
    ck('R3 黄旗の後の停止車両（' + label + '）は距離換算の秒数を言わない', /停止車両/.test(said) && !/4\.2/.test(said) && (want ? said.includes(want) : !/\d秒/.test(said)), said);
  }
  // R-316-5 待機中の接近コール
  {
    const h = await boot();
    const ev = (stage, idx, delta, prio) => ({ type: 'radio', trigger: 'multiclass', stage, class_name: 'GTP', delta, count: 1, gap_source: 'sdk_est_time', target_car_idx: idx, target_car_number: String(idx), shape: 'single', clusters: [1], prio, message: 'x' });
    h.ev("speak('停止車両。',{prio:0,kind:'x'})"); await h.sleep(100);
    await h.bridge(ev(1, 9, 5.8, 4)); await h.bridge(ev(2, 9, 2.9, 1)); await h.bridge(ev(2, 10, 2.8, 1)); await h.sleep(200);
    const q = json(h, 'speakQueue.map(x=>x.text)');
    ck('R5 同じ車の2秒は待機中の6秒と入れ替わり、別の車の2秒も残る', q.length === 2 && q.every(t => /後方2秒以内/.test(t) && !/\d\.\d/.test(t)), q);   // 317：小数の秒差は読まない。318：第2段は2秒（Owner確定）。待機中の6秒（5.8）は残らず、同じ車は1回、別の車の2秒も残る
    ck('R5b 待ちすぎた秒数は再生前に捨てる', h.ev('speakQueue[0].precheck()') === true && h.ev('(()=>{const n=Date.now;Date.now=()=>n()+3500;const r=speakQueue[1].precheck();Date.now=n;return r})()') === false);
  }
  // R-316-6 訂正と指定の言い方
  {
    const h = await boot();
    const yes = ['さっきのピットは参考にしないで', '今のピットの記録は使わないで。', 'さっきのピットはタイヤも替えた', '前のピットでタイヤ交換したから', 'ignore the last stop'];
    const no = ['今のピットでタイヤ交換した方がいい？', '今のピットはタイヤ交換しないでいこう', 'さっきのピット、タイヤ交換してないよね？', 'さっきのピットでタイヤ交換した？', '今のピットでタイヤ交換しよう', 'さっきのピットはタイヤ交換してない', 'さっきのピットは使わないでいいかな', 'should I ignore the last stop?'];
    const got = t => h.ev(`isPitRecordCorrection(${JSON.stringify(t)})`);
    ck('R6 訂正と言い切った発話だけを訂正にする', yes.every(got) && !no.some(got), { yes: yes.filter(t => !got(t)), no: no.filter(got) });
    h.ev("lastTelemetry={race_instance_id:'r',session_num:2,lap:5,competitors:[{car_idx:13,car_number:'13',rel_gap_s:-4}]}");
    const watch = t => h.ev(`(()=>{pitWatchState.target=null;const r=noteDriverWatchTarget(${JSON.stringify(t)});return !!r&&pitWatchState.target?.car_idx===13})()`);
    const wy = ['13番を監視して', '13番を見てて', '13番をマークしておいて', 'watch car 13'], wn = ['13番を追ってる？', '13番を監視しないで', '13番を追ってるんだけど', '13番を監視した方がいい？'];
    ck('R6b 監視指定は指示の形だけ', wy.every(watch) && !wn.some(watch), { wy: wy.filter(t => !watch(t)), wn: wn.filter(watch) });
  }
  // R-316-7 監視対象の入替り
  {
    const h = await boot();
    const run = steps => json(h, `(()=>{pitWatchState.scope='';pitOutcomeState.pending=null;return ${JSON.stringify(steps)}.map(([lap,c,pit])=>{const v=pitWatchView({race_instance_id:'r',session_num:2,lap,on_pit_road:!!pit,source_frame_sequence:lap,competitors:c});return v?v.car_number+':'+v.rel_gap_s:null})})()`);
    const c = (i, rel, more) => Object.assign({ car_idx: i, car_number: String(i), rel_gap_s: rel }, more || {});
    let r = run([[1, [c(12, -0.8), c(13, 9)]], [15, [c(12, -48), c(13, 1.5)]], [16, [c(12, -48), c(13, 30)]]]);
    ck('R7 範囲を外れた対象は10秒以内の車へ移り、前後とも10秒超なら対象なし', r[0] === '12:-0.8' && r[1] === '13:1.5' && r[2] === null, r);
    r = run([[1, [c(12, 3)]], [2, [c(12, 28, { on_pit: true, on_pit_frame: 2 }), c(13, 2)]], [3, [c(12, 27), c(13, 2)]]]);
    ck('R7b 相手が先にピットへ入って離れても追い続ける', r.every(x => x && x.startsWith('12:')), r);
    r = run([[1, [c(12, 3)]], [2, [c(12, 3), c(13, 2)], true], [3, [c(12, 25), c(13, -2)]]]);
    ck('R7c 自車ピット中は保持し、ピット後は選び直す', r[1] === '12:3' && r[2] === '13:-2', r);
  }
  // R-316R-1 他車の話で自車の記録を外さない（実rendererの発話入口）
  for (const [say, want] of [['前の車、さっきのピットでタイヤ交換したよ', 'chat'], ['13番はさっきのピットでタイヤ交換したよ', 'chat'], ['前の車はさっきのピットでタイヤ交換してたよ', 'chat'], ['2番手の車、さっきのピットで修理してたよ', 'chat'],
    ['佐藤はさっきのピットでタイヤ交換したよ', 'ask'], ['さっきのピットで佐藤がタイヤ交換した', 'ask'], ['さっきのピット、タイヤ交換したよ', 'drop'], ['さっきのピットでタイヤ替えちゃった', 'drop'], ['俺はさっきのピットでタイヤ交換した', 'drop'],
    ['さっきのピットでタイヤ交換してたよ、あの黄色いの', 'ask'], ['さっきのピットでタイヤ交換してたよ、マックス', 'ask'], ['さっきのピットでタイヤ交換してたよ、あの車', 'ask'], ['さっきのピット、タイヤ交換してた、あのBMW', 'ask'],
    ['さっきのピットでタイヤ交換してた', 'ask'], ['さっきのピットでタイヤ交換したよ、マックス', 'ask'], ['佐藤のさっきのピットは使わないで', 'ask'], ['さっきのピットは使わないで、あの黄色いの', 'ask'], ["ignore the last stop, Max's", 'ask'],
    ['俺はさっきのピットでタイヤ交換してた', 'drop'], ['さっきのピットは使わないでください', 'drop'], ['さっきのピットは参考にしないで、タイヤ替えたから', 'drop'], ['ignore the last stop, we changed tyres', 'drop'],
    ['ignore the last stop we saw from Max', 'ask'], ['あの車がタイヤ替えたから、さっきのピットは使わないで', 'ask'], ['さっきのピットはあの車がタイヤ替えたから使わないで', 'ask'], ['さっきのピットは使わないで、あの車がタイヤ替えたから', 'ask'],
    ['さっきのピットでタイヤ交換したよ。比較から外して', 'drop'], ['タイヤ替えたから、さっきのピットは使わないで', 'drop'], ['ごめん、さっきのピットは参考にしないで', 'drop'], ['さっきのピットでタイヤ交換したから比較から外して', 'drop'], ['さっきのピットでタイヤ交換したから、あの記録は使わないで', 'drop'],
    ['13番、監視して', 'watch'], ['13番、見ておいて', 'watch'], ['後ろの13番、マークして', 'watch']]) {
    const h = await boot();
    const s = h.raceSnap({ race: 'sub:p', driver: 7, session: 2, lap: 5, fuel: 30, frame: 101 });
    await h.bridge({ type: 'telemetry_live', lap: 5, laps_total: 20, fuel: 30, session_type: 'Race', on_track: true, on_pit_road: false, pit_loss_scope: { track: 'T', car_model: 'G' }, competitors: [{ car_idx: 13, car_number: '13', rel_gap_s: -4, gap_s: -4 }], race_instance_id: s.race_instance_id, session_num: 2, bridge_process_epoch: s.bridge_process_epoch, canonical_snapshot_id: s.snapshot_id, canonical_snapshot_sequence: 1, source_frame_sequence: 101 });
    await h.say(say); await h.sleep(300);
    const sent = h.state.ws.filter(m => m.includes('pit_sample_invalidate')).length, chats = h.state.chats.length, watching = h.ev('pitWatchState.target&&pitWatchState.target.source') === 'driver_declared';
    const got = sent ? 'drop' : watching && !chats ? 'watch' : chats ? 'chat' : 'ask';
    ck('R9 発話「' + say + '」→' + want, got === want, { got, sent, chats, watching });
  }
  // R-316R-2 長い返事の後ろで待った6秒コール
  for (const [label, waitMs, closing, want, G = 3.6] of [['返事2秒・秒差が安定（5.8のまま）', 2000, true, 'number', 5.8], ['返事2秒・待機中に5.8→3.6秒へ変動（古い5.8秒は読まない）', 2000, true, 'number'], ['返事4秒・接近継続', 4000, true, 'late'], ['返事4秒・接近が消えた', 4000, false, 'silent'], ['返事4秒・別の車が接近', 4000, 'other', 'silent']]) {
    const h = await boot({ audioPlay: () => Promise.resolve() });
    const s = h.raceSnap({ race: 'sub:m', driver: 7, session: 2, lap: 5, fuel: 30, frame: 101 });
    const tel = () => h.bridge({ type: 'telemetry_live', lap: 5, laps_total: 20, fuel: 30, session_type: 'Race', on_track: true, on_pit_road: false, faster_behind: closing ? [{ car_idx: closing === 'other' ? 10 : 9, class_name: 'GTP', gap_s: G, closing: true }] : [], race_instance_id: s.race_instance_id, session_num: 2, bridge_process_epoch: s.bridge_process_epoch, canonical_snapshot_id: s.snapshot_id, canonical_snapshot_sequence: 1, source_frame_sequence: 101 });
    await tel();
    h.ev("speak('今の燃料と残り周回の返事を長めに話しています。',{prio:2,kind:'reply'})"); await h.sleep(200);
    await h.bridge({ type: 'radio', trigger: 'multiclass', stage: 1, class_name: 'GTP', delta: 5.8, count: 1, gap_source: 'sdk_est_time', target_car_idx: 9, target_car_number: '9', shape: 'single', clusters: [1], prio: 4, approach_limit_s: 6, message: 'x' });
    await h.sleep(waitMs); await tel();
    for (let i = 0; i < 5; i++) { const a = h.state.audios[h.state.audios.length - 1]; if (a && a.finish) a.finish(); await h.sleep(400); await tel(); }
    const done = json(h, '__tr').filter(x => x[1] === 'spoken').map(x => x[0]).filter(t => /GTP/.test(t));
    const noDecimal = done.every(t => !/\d\.\d/.test(t));   // 317：小数の秒差は発話に出さない（Owner指定）
    const ok = want === 'number' ? done.length === 1 && /後方6秒以内/.test(done[0]) && noDecimal : want === 'late' ? done.length === 1 && /後方(?:接近|6秒以内)/.test(done[0]) && noDecimal : done.length === 0;
    ck('R10 ' + label, ok, { done, tr: json(h, '__tr') });
  }
  console.log(`B316 repair: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error('FATAL', e && e.stack || e); process.exit(1); });
