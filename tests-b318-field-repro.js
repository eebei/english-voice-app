#!/usr/bin/env node
'use strict';
// 318 会話：12/7 Monza の実走原文（Bridge debug log、pitwall-local-evidence/b318-field-20261207/）から固定した失敗入力。
// 実 renderer.html・実 local-intent-router.js の入口を通す。Bridge(python)・実LLM・実音声・実機は含まない。
// 入力の数値は原文の症状を再現する推定値（原文はテレメトリの全項目を保存していない）。
const H = require('./tests-fullrenderer-harness.js');
let pass = 0, fail = 0;
const ck = (name, ok, detail) => { if (ok) { pass++; console.log('✅ ' + name); } else { fail++; console.error('❌ ' + name + ' -> ' + JSON.stringify(detail === undefined ? null : detail).slice(0, 700)); } };
const RACE = 'sub:90654024';
async function boot(extra = {}) {
  const h = H.boot({ chat: () => ({ text: 'LLM-REPLY。' }) });
  await h.sleep(300);
  h.enterRace({ race: RACE, track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020', carClass: 'GT3' });
  h.w.eval('globalThis.__said=[];const _am=addMsg;addMsg=function(r,t){if(r===\'ai\')__said.push(String(t));return _am.apply(this,arguments)}');
  await h.live(Object.assign({ type: 'telemetry_live', lap: 17, laps_total: 21, fuel: 21.4, session_type: 'Race', on_track: true, on_pit_road: false, position: 39, class_position: 30, gap_ahead: 39.39, gap_behind: null }, extra), { race: RACE, lap: extra.lap === undefined ? 17 : extra.lap, fuel: extra.fuel === undefined ? null : extra.fuel });
  return h;
}
const said = h => JSON.parse(h.w.eval('JSON.stringify(__said)'));
async function ask(h, text) { const b = said(h).length, c = h.state.chats.length; await h.say(text); await h.sleep(80); return { text: said(h).slice(b).join(' / '), chatCalls: h.state.chats.length - c }; }

(async () => {
  {
    const h = await boot({ race_instance_id: RACE, session_num: 2 });
    const askRejoin = '俺より前で走ってる連中がピットインして、その後 ブレンドした時、俺 何番手 ぐらいまで復帰できそう？';
    const reportStops = '12番目と13番目の車が今 ピットインしてるけど。';
    const first = await ask(h, askRejoin);
    const next = await ask(h, reportStops);
    ck('319 前走車が止まった場合、根拠の足りない復帰順位は即答で保留', first.chatCalls === 0 && /相手のピットロスと合流時の車間/.test(first.text), first);
    ck('319 ピットインの追質問は本人申告と扱い、順位を捏造しない', next.chatCalls === 0 && /ドライバー報告.*復帰順位はまだ出せない/.test(next.text), next);
    h.dom.window.close();
  }
  // C-1：実走 54603–54606行。同クラスの遠い車のF2差（755.6秒）を「GTPの後方」として答えた
  {
    const h = await boot({ competitors: [{ car_idx: 12, car_number: '19', class_pos: 40, gap_s: 755.6 }, { car_idx: 3, car_number: '5', class_pos: 29, gap_s: -39.4 }], faster_behind: [] });
    const r = await ask(h, '今も GDP きてます。');
    ck('C-1a 速いクラスが観測されていない時、同クラスの遠い車の秒差（755.6）を答えない', !/755|#19/.test(r.text), r);
    ck('C-1b 数を作らず「確定できない」と言う', /確定できない|観測できない|見えていない/.test(r.text), r);
    h.dom.window.close();
  }
  // C-1c：速いクラスが実測されている時は、圏内（6秒／2秒）か「後方接近」。小数の秒差は読まず、遠い値は採らない
  for (const [label, fb, want] of [['5.2秒→6秒圏内', [{ car_idx: 40, class_name: 'GTP', gap_s: 5.2, closing: true }], /GTP、後方6秒以内/], ['1.8秒→2秒圏内', [{ car_idx: 40, class_name: 'GTP', gap_s: 1.8, closing: true }], /GTP、後方2秒以内/],
    ['8秒→後方接近', [{ car_idx: 40, class_name: 'GTP', gap_s: 8, closing: true }], /GTP、後方接近/], ['closing偽の20秒は「接近」と言わない', [{ car_idx: 40, class_name: 'GTP', gap_s: 20, closing: false }], /確定できない/], ['closing偽の5秒は圏内だけ言い接近と言わない', [{ car_idx: 40, class_name: 'GTP', gap_s: 5, closing: false }], /GTP、後方6秒以内。詰めてはいない/], ['closing偽の1.5秒も同様', [{ car_idx: 40, class_name: 'GTP', gap_s: 1.5, closing: false }], /GTP、後方2秒以内。詰めてはいない/], ['closingが無い（不明）の20秒', [{ car_idx: 40, class_name: 'GTP', gap_s: 20 }], /確定できない/], ['755.6秒は採らない', [{ car_idx: 40, class_name: 'GTP', gap_s: 755.6, closing: false }], /確定できない/]]) {
    const h = await boot({ faster_behind: fb, competitors: [] });
    const r = await ask(h, 'GTP来てる？');
    ck('C-1c ' + label, want.test(r.text) && !/\d\.\d/.test(r.text) && !/755/.test(r.text) && (!/closing偽|不明/.test(label) || !/後方接近/.test(r.text)), r);
    h.dom.window.close();
  }
  // C-2：実走 14522–15032行。首位周回は「取得できない」と答えた後、追質問に「その機能は持ってない」「SDKが提供していない」と矛盾した（LLMの作り話）
  {
    // 全車snapshotの首位車の周回で補う／補えない時は「取れていない」。機能が無いとは言わない。追質問もローカルで、LLMへ回さない。
    const h = await boot({ leaders: { overall: null, player_class: { car_idx: 3, class_pos: 1, gap_s: -60, lap: null } } });
    const r1 = await ask(h, 'じゃあ何週目ぐらいに トップが何週目に入った時点でビットアウトできるんだ。俺は。');
    ck('C-2a 首位周回が取れない時は「今は取れていない」と言う', /取れていない/.test(r1.text) && !/機能|SDK|持って/.test(r1.text) && r1.chatCalls === 0, r1);
    for (const q of ['取得しとけよ。', 'データ 届いてるはずだぞ。', 'そのデータを教えろよ。']) {
      const r = await ask(h, q);
      ck('C-2b 追質問「' + q + '」はLLMの作り話にせず、取れていないと答える', /首位の周回数は今は取れていない/.test(r.text) && !/機能|SDK|持って/.test(r.text) && r.chatCalls === 0, r);
    }
    h.dom.window.close();
  }
  {
    const h = await boot({ leaders: { overall: null, player_class: { car_idx: 3, class_pos: 1, gap_s: -60, lap: 5 } } });
    const r = await ask(h, '今 クラス首位は何周目？');
    ck('C-2c leadersに周回があればそれを答える', /クラス首位は5周目/.test(r.text) && r.chatCalls === 0, r);
    h.dom.window.close();
  }
  // C-2d：leadersに周回が無くても、同じ新しさの全車snapshotにクラス首位の周回があればそれを答える（無いものは作らない）
  {
    const F = require('./desktop/field-snapshot.js');
    const h = await boot({ leaders: { overall: null, player_class: { car_idx: 3, class_pos: 1, gap_s: -60, lap: null } } });
    const mk = (i, no, o) => Object.assign({ i, no: String(no), c: 1, r: 'car', p: i + 1, cp: i + 1, l: 5, lc: 4, d: 0.4, f2: 0, est: 0, ll: 108.2, pit: 0, s: 3, st: 'ok' }, o);
    const cars = [mk(0, 7, { p: 12, cp: 3 }), mk(3, 23, { p: 1, cp: 1, l: 6, lc: 5 }), mk(4, 44, { c: 2, p: 2, cp: 1, l: 7, lc: 6 })];
    const s = { type: 'field_snapshot', schema_version: 1, seq: 1, race_instance_id: RACE, session_num: 2, bridge_process_epoch: 'e1', source_frame_sequence: 1, session_time_s: 501, observed_at: Date.now() / 1000,
      player_car_idx: 0, roster_session_num: 2, roster_update: 1, generation: 1, gen: 'consistent', ok: true, sample_interval_s: 1.0, counts: { target: 3, observed: 3, departed: 0, missing: 0, other: 0 }, events: [], cars };
    const why = F.check(s); if (why) throw new Error('synthetic snapshot invalid: ' + why);
    await h.bridge(s);
    const r = await ask(h, '今 クラス首位は何周目？');
    ck('C-2d 全車snapshotの同クラス首位（別クラスの首位は採らない）の周回で補う', /クラス首位は6周目/.test(r.text) && r.chatCalls === 0, r);
    h.dom.window.close();
  }
  // R-318-2：「取れていない」直後でも、別の質問を首位周回の答えにしない（運転判断に関わる質問）
  {
    for (const q of ['まだ走れる？', 'なぜ今ピットなんだ？', 'まだ何周ある？', 'GTPどうなってる？', 'どうなってる？', '教えて', 'なんで？']) {
      const h = await boot({ leaders: { overall: null, player_class: { car_idx: 3, class_pos: 1, gap_s: -60, lap: null } } });
      await ask(h, 'トップは今何周目？');
      const r = await ask(h, q);
      ck('R-318-2 「' + q + '」は首位周回の答えに化けない', !/首位.{0,4}(?:は\d+周目|周回数は今は取れていない)/.test(r.text), r);
      h.dom.window.close();
    }
    // 別の話題が挟まったら、後の「取得しとけよ」は首位周回へ戻さない
    const h = await boot({ leaders: { overall: null, player_class: { car_idx: 3, class_pos: 1, gap_s: -60, lap: null } } });
    await ask(h, 'トップは今何周目？'); await ask(h, '今何位？');
    const r = await ask(h, '取得しとけよ。');
    ck('R-318-2b 別の話題（順位）が挟まった後は、追質問を首位周回に戻さない', !/首位.{0,4}周回数は今は取れていない/.test(r.text), r);
    h.dom.window.close();
  }
  // C-3：実走 12331–14175行。修理の相談は「持ち合わせていない」、復帰周回差の質問は「ピット宣言」と取り違えて「現在のプランを確認できない」だった
  {
    const lv = { overall: null, player_class: { car_idx: 3, class_pos: 1, gap_s: -60, lap: 6 } };
    const h = await boot({ damage_s: 300, lap: 5, session_time_remaining_s: 1500, leaders: lv });
    const r1 = await ask(h, 'optional リペアが5分あるけどこれ？  どう思う？');
    ck('C-3a 修理の相談に、保存値（修理残り・周回番号・残り時間）で答える。周回番号の差を周回遅れと言わない（R-318-3）。持ち合わせていない、とは言わない', /修理残り/.test(r1.text) && /首位は6周目、自分は5周目。周回遅れかは今は確定できない/.test(r1.text) && !/\d周差|周回遅れ\d/.test(r1.text) && /残り/.test(r1.text) && !/持ち合わせ/.test(r1.text) && r1.chatCalls === 0, r1);
    ck('C-3a2 復帰後の周回差を予測で言わない', /予測では言わない/.test(r1.text) && !/復帰後.{0,6}\d+周/.test(r1.text), r1);
    const r2 = await ask(h, 'すでに ワンラップダウン だろう。今 これで。  何週 ダウンになってピットアウトするか教えて。');
    ck('C-3b 「何週ダウンでピットアウトするか」をピット宣言と取り違えない（現在のプランを確認できない、と言わない）', !/プランを確認できない|適用していない/.test(r2.text) && /修理残り|周差|予測では言わない/.test(r2.text) && r2.chatCalls === 0, r2);
    h.dom.window.close();
  }
  {
    // 値が取れていない時は、取れていないと言う（数を作らない）
    const h = await boot({ damage_s: null, lap: 5, leaders: { overall: null, player_class: { car_idx: 3, class_pos: 1, gap_s: -60, lap: null } } });
    const r = await ask(h, 'optional リペアが5分あるけどこれ？  どう思う？');
    ck('C-3c 修理残りも首位周回も無い時は「取れていない」と言い、数を作らない', /修理の残り時間は取れていない/.test(r.text) && /周回差は取れていない/.test(r.text) && !/\d+周差/.test(r.text), r);
    h.dom.window.close();
  }
  {
    // 修理中の報告・ほかの発話は相談にしない
    const h = await boot({ damage_s: 33.9, lap: 5, leaders: { overall: null, player_class: { car_idx: 3, class_pos: 1, gap_s: -60, lap: 6 } } });
    const r = await ask(h, 'だから今 オプショナル リペア やってんだよ。');
    ck('C-3d 修理中だという報告は相談として扱わない', !/予測では言わない/.test(r.text), r);
    h.dom.window.close();
  }
  // R-318-3：周回番号の差（首位が先に周回線を越えただけで1）を「1周差／周回遅れ」と言わない。完了周＋周回内位置で1周以上の差が確かな時だけ周回遅れと言う
  for (const [label, own, lead, want] of [['首位が先に線を越えただけ（周回遅れではない）', { lc: 4, d: 0.9 }, { lc: 5, d: 0.2 }, /首位と同一周回。周回遅れではない/], ['1周以上の差が確か（周回遅れ1周）', { lc: 4, d: 0.3 }, { lc: 5, d: 0.5 }, /周回遅れ1周/], ['2周以上', { lc: 3, d: 0.1 }, { lc: 5, d: 0.6 }, /周回遅れ2周/]]) {
    const F = require('./desktop/field-snapshot.js');
    const h = await boot({ damage_s: 300, lap: own.lc + 1, session_time_remaining_s: 1500, leaders: { overall: null, player_class: { car_idx: 3, class_pos: 1, gap_s: -30, lap: lead.lc + 1 } } });
    const mk = (i, no, o) => Object.assign({ i, no: String(no), c: 1, r: 'car', p: i + 1, cp: i + 1, l: 5, lc: 4, d: 0.4, f2: 0, est: 0, ll: 108.2, pit: 0, s: 3, st: 'ok' }, o);
    const cars = [mk(0, 7, { p: 12, cp: 3, lc: own.lc, d: own.d, l: own.lc + 1 }), mk(3, 23, { p: 1, cp: 1, lc: lead.lc, d: lead.d, l: lead.lc + 1 })];
    const s = { type: 'field_snapshot', schema_version: 1, seq: 1, race_instance_id: RACE, session_num: 2, bridge_process_epoch: 'e1', source_frame_sequence: 1, session_time_s: 501, observed_at: Date.now() / 1000,
      player_car_idx: 0, roster_session_num: 2, roster_update: 1, generation: 1, gen: 'consistent', ok: true, sample_interval_s: 1.0, counts: { target: 2, observed: 2, departed: 0, missing: 0, other: 0 }, events: [], cars };
    const why = F.check(s); if (why) throw new Error('synthetic snapshot invalid: ' + why);
    await h.bridge(s);
    const r = await ask(h, 'optional リペアが5分あるけどこれ？  どう思う？');
    ck('R-318-3 ' + label, want.test(r.text) && !/\d周差/.test(r.text), r);
    h.dom.window.close();
  }
  // C-4：実走 50015–50019行。ボックス（PlayerCarPitSvStatus=2＝サービス完了後、速度0）で「16リッター級みたい」→「追加3.9Lを推奨。燃料上は21周目までに入る必要がある」と、
  //   出発前に指示の口調で次のピットを提案した。R-318-4：抑えるのは状態1（実行中）だけ。完了後は事実（量・不足量）を答え、指示の口調を付けない。
  for (const [label, status, want, not] of [
    ['状態1（実行中）：いまの量だけ、過不足は作業が終わってから', 1, /ピット作業中。いまの燃料は29\.1L。過不足は、作業が終わってから/, /足りない|推奨|周目までに/],
    ['状態100（サービスが正常でない）：「作業中」と言わない', 100, /サービスが正常に進んでいない/, /ピット作業中|足りない|推奨/],
    ['状態2（完了）：抑えず、通常の確定値の答え（作業中とは言わない）', 2, /現在燃料29\.1L/, /ピット作業中|作業が終わってから/],
    ['状態0（ボックス待機・作業前）：抑えない', 0, /現在燃料29\.1L/, /ピット作業中|作業が終わってから/],
  ]) {
    const h = await boot({ fuel: 29.1, on_pit_road: true, on_track: false, pit_service_status: status, laps_total: 21 });
    const r = await ask(h, '16リッター 級 みたい。');
    ck('C-4 ' + label, want.test(r.text) && !not.test(r.text) && r.chatCalls === 0, r);
    h.dom.window.close();
  }
  {
    const h = await boot({ fuel: 21.4, on_pit_road: false, pit_service_status: 0 });
    const r = await ask(h, '燃料は足りる？');
    ck('C-4 走行中の燃料の質問は、ピット作業中の案内にしない', !/ピット作業中/.test(r.text), r);
    h.dom.window.close();
  }
  {
    // 完了後の答えは、量・不足量の事実を残し、指示の口調（推奨／入る必要がある）だけを除く（実走50019行の原文で）
    const R = require('./desktop/local-intent-router.js');
    const real = '現在燃料29.1L。ゴールまで約0.3L足りない。余裕1周分(約3.7L)込みで追加3.9Lを推奨。燃料上は21周目までに入る必要がある。クリーン3周からの推定。';
    const out = R.calmFuelAfterService(real);
    ck('R-318-4 完了後の答えから、推奨・「入る必要がある」だけを除き、事実を残す', out === '現在燃料29.1L。ゴールまで約0.3L足りない。クリーン3周からの推定。', out);
    ck('R-318-4c 「入る必要はない」の安心の文は残す', R.calmFuelAfterService('現在燃料35.0L。最後まで足りる。もう一度入る必要はない。') === '現在燃料35.0L。最後まで足りる。もう一度入る必要はない。');
    ck('R-318-4b 指示の口調が無い答えはそのまま', R.calmFuelAfterService('現在燃料21.4L。最後まで足りる。') === '現在燃料21.4L。最後まで足りる。');
  }
  // C-6：実走 7243–7404行（21:58、SessionState 1・順位未付与）。「このクラスのグリッド何番か」→ LLMの汎用文、続く「ちなみに9番手です」は「了解」だけで記録されなかった
  {
    const h = await boot({ position: 0, class_position: 0, lap: 0 });
    const r1 = await ask(h, '俺のこのクラスのグリッド 何番か知ってる？');
    ck('C-6a グリッドが取れない時は理由を言う（LLMへ回さず、数を作らない）', /グリッド順位はまだ取れていない/.test(r1.text) && !/スタート後に言う/.test(r1.text) && !/\d番手/.test(r1.text) && r1.chatCalls === 0, r1);
    const grid319 = await ask(h, 'るな は 俺の 予選順位わかる？ グリッド 順だね。グリッド');
    ck('319 実走グリッド照会は未取得を即答', grid319.chatCalls === 0 && /グリッド順位はまだ取れていない/.test(grid319.text), grid319);
    const r2 = await ask(h, 'ちなみに 9 番手です。');
    ck('C-6b 申告は「ドライバー申告」として記録する', /クラス9番手.{0,12}ドライバー申告/.test(r2.text) && r2.chatCalls === 0, r2);
    const r3 = await ask(h, 'グリッド何番だった？');
    ck('C-6c 以後の質問には、出所（申告）つきで同じ値を答える', /グリッドはクラス9番手。ドライバー申告の値/.test(r3.text) && r3.chatCalls === 0, r3);
    h.dom.window.close();
  }
  {
    // 文脈なしの「9番手」は、グリッドとして記録しない（レース中の順位の発話など）
    const h = await boot({});
    const r = await ask(h, '今 9番手です。');
    const r2 = await ask(h, 'グリッド何番？');
    ck('C-6d グリッドの文脈が無い「9番手です」は記録しない', /取れていない/.test(r2.text) && !/9番手/.test(r2.text), { r, r2 });
    h.dom.window.close();
  }
  // R-318-5：レース中の質問・現在順位の報告・用語の質問を、グリッドの答え／記録にしない
  {
    const h = await boot({ lap: 17 });
    const g1 = await ask(h, 'グリッドって何番だった？');
    ck('R-318-5b 走行中は「スタート後に言う」と約束しない（取れていない・開始時の記録が無い・申告で記録）', /開始時の記録が無い/.test(g1.text) && !/スタート後に言う/.test(g1.text), g1);
    const g2 = await ask(h, '今は7番手です。');
    const g3 = await ask(h, 'グリッドは何番？');
    ck('R-318-5a 現在を指す「今は7番手です」を、グリッドとして記録しない', !/記録した/.test(g2.text) && !/7番手/.test(g3.text) && /開始時の記録が無い/.test(g3.text), { g2, g3 });
    h.dom.window.close();
  }
  for (const q of ['グリッド走行って何？', '予選順位のこと教えて', 'スタート位置とは？', 'グリッドの並び方の説明をして']) {
    const h = await boot({ lap: 17 });
    const r = await ask(h, q);
    ck('R-318-5c 「' + q + '」はグリッド順位の答えにならない', !/グリッド順位は|グリッドはクラス/.test(r.text), r);
    h.dom.window.close();
  }
  // C-5：実走12/7 デブリーフ（元ログ63499行）。2周目の停止は黒旗（SessionFlags 0x10000）と修理317秒が同じ停止に記録されていたのに、
  //   「2周目の停止はペナルティだった。何がきっかけでペナルティを受けた？」と目的を断定した。Bridgeの分類（penalty）は変えない。
  {
    const D = require('./desktop/debrief-outcome.js');
    const ev = (relation, penState, repair) => ({ schema_version: 1, race_instance_id: 'sub:90654024', session_num: 2,
      pit_event_id: 'sub:90654024:session-2:pit-1', driver_pit_sequence: 1, entry: { lap: 2 }, exit: { lap: 3 },
      execution_relation: relation, penalty_evidence: { state: penState, authority: 'iRacing SessionFlags' },
      service: { fuel_added_l: 7.93, lane_total_s: 283.5, stall_s: 267.98, repair_s: repair }, plan_reference: { decision_id: 'd1', selected_plan: 'A', target_lap: 12 } });
    const plan = { available: true, records: [{ decision_id: 'd1', race_instance_id: 'sub:90654024', session_num: 2, phase: 'invalidated',
      reason: 'penalty_pit', execution_relation: 'penalty', terminal_pit_event_id: 'sub:90654024:session-2:pit-1', resolved_pit_sequence: 1,
      selected_plan: 'A', target_lap: 12 }] };
    const run = (e, withPlan) => { const o = D.fromSummary({ race_instance_id: 'sub:90654024', session_num: 2, pit_events: [e], ...(withPlan ? { plan_outcomes: plan } : {}) });
      return { q: D.firstQuestion(o, 'ja'), panel: D.lines(o, [], [], 'ja').join('\n'), en: D.firstQuestion(o, 'en'), o }; };
    const both = run(ev('penalty', 'true', 317.0));
    const bothPlan = run(ev('penalty', 'true', 317.0), true);
    ck('R-318-6a 黒旗＋修理の停止に結合したPlanの失効理由も、ペナルティと断定しない',
      /Plan A（12周目） → 失効：黒旗・修理の停止（目的は未確定） \(Pit 1\)/.test(bothPlan.panel) && !/ペナルティ/.test(bothPlan.panel)
      && bothPlan.o.plans[0].reason === 'penalty_pit', bothPlan.panel);
    const flagPlan = run(ev('penalty', 'true', 0.0), true);
    ck('R-318-6b 黒旗のみの停止は、Planの失効理由も従来どおり「失効：ペナルティピット」',
      /Plan A（12周目） → 失効：ペナルティピット \(Pit 1\)/.test(flagPlan.panel), flagPlan.panel);
    const bothPlanEn = D.lines(bothPlan.o, [], [], 'en').join('\n');
    ck('R-318-6c 英語も同じ（penaltyと断定しない）', /invalidated by a black-flag and repair stop/.test(bothPlanEn) && !/penalty/i.test(bothPlanEn), bothPlanEn);

    ck('C-5a 黒旗＋修理：目的を断定せず、黒旗の観測と修理の記録を別の事実として言う（実走原文）',
      /2周目の停止では、黒旗の観測と修理の記録の両方がある/.test(both.q) && !/ペナルティだった|ペナルティを受けた/.test(both.q)
      && /黒旗を観測・修理の記録あり（目的は未確定）/.test(both.panel) && !/ペナルティ（black flag確認）/.test(both.panel)
      && !/317|268|283/.test(both.q + both.panel) && !/was a penalty/.test(both.en)
      && both.o.pits[0].relation === 'penalty', both);
    const flagOnly = run(ev('penalty', 'true', 0.0));
    ck('C-5b 黒旗のみ：従来どおり（Bridgeの黒旗確認をペナルティとして聞く）',
      /2周目の停止はペナルティだった/.test(flagOnly.q) && /ペナルティ（black flag確認）/.test(flagOnly.panel) && !/修理/.test(flagOnly.q + flagOnly.panel), flagOnly);
    const repairOnly = run(ev('unresolved', 'false', 58.5));
    ck('C-5c 修理のみ：黒旗・ペナルティと言わず、修理は記録の有無だけ（秒数を読まない）',
      !/黒旗|ペナルティ/.test(String(repairOnly.q) + repairOnly.panel) && /修理の記録あり/.test(repairOnly.panel) && !/58/.test(repairOnly.panel), repairOnly);
  }
  console.log(`B318 field repro: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})();
