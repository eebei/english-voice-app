#!/usr/bin/env node
'use strict';
// 317 会話：車番を指定した他車の直近周・平均・クラス順位。実 renderer.html・実 local-intent-router.js・実 field-snapshot.js の入口を通す。
// Bridge(python)・実LLM・実音声・実機は含まない。「実走#15の4質問」の原文は未入手のため、原文由来の試験はここに含めない。
const H = require('./tests-fullrenderer-harness.js');
const F = require('./desktop/field-snapshot.js');
let pass = 0, fail = 0;
const ck = (name, ok, detail) => { if (ok) { pass++; console.log('✅ ' + name); } else { fail++; console.error('❌ ' + name + ' -> ' + JSON.stringify(detail === undefined ? null : detail).slice(0, 700)); } };

const RACE = 'sub:2002';
let seq = 0;
function car(i, no, o = {}) {
  return Object.assign({ i, no: String(no), c: 1, r: 'car', p: i + 1, cp: i + 1, l: 8, lc: 7, d: 0.4, f2: 0, est: 0, ll: 108.234, pit: 0, s: 3, st: 'ok' }, o);
}
function snap(cars, o = {}) {
  const rows = cars;
  const ob = rows.filter(r => r.st === 'ok').length;
  const s = { type: 'field_snapshot', schema_version: 1, seq: ++seq, race_instance_id: o.race || RACE, session_num: o.session === undefined ? 2 : o.session,
    bridge_process_epoch: 'e1', source_frame_sequence: seq, session_time_s: 500 + seq, observed_at: Date.now() / 1000, player_car_idx: o.own === undefined ? 0 : o.own,
    roster_session_num: o.session === undefined ? 2 : o.session, roster_update: 1, generation: 1, gen: 'consistent', ok: true, sample_interval_s: 1.0,
    counts: { target: rows.length, observed: ob, departed: rows.length - ob, missing: 0, other: 0 }, events: [], cars: rows };
  const why = F.check(s); if (why) throw new Error('synthetic snapshot invalid: ' + why);
  return s;
}

async function boot() {
  const h = H.boot({ chat: () => ({ text: 'LLM-REPLY。' }) });
  await h.sleep(300);
  h.enterRace({ race: RACE, track: 'Suzuka', car: 'Porsche 963', carClass: 'GTP' });
  h.w.eval('globalThis.__said=[];globalThis.__usr=[];const _am=addMsg;addMsg=function(r,t){if(r===\'ai\')__said.push(String(t));if(r===\'user\')__usr.push(String(t));return _am.apply(this,arguments)}');
  await h.live({ type: 'telemetry_live', lap: 8, laps_total: 40, fuel: 40, session_type: 'Race', on_track: true, on_pit_road: false, position: 5, class_position: 3, gap_ahead: 2.1, gap_behind: 3.3 }, { race: RACE, driver: 7, session: 2, lap: 8, fuel: 40, frame: 101 });
  return h;
}
const said = (h) => JSON.parse(h.w.eval('JSON.stringify(__said)'));
async function ask(h, text) {
  const before = said(h).length, chats = h.state.chats.length;
  await h.say(text); await h.sleep(60);
  const out = said(h).slice(before);
  return { text: out.join(' / '), chatCalls: h.state.chats.length - chats };
}
const feed = async (h, cars, o) => { await h.bridge(snap(cars, o)); };

(async () => {
  {
    const h = await boot();
    const questions = [
      'なあなあ 後ろの ゼッケン 3番 何秒台？',
      '後ろの ゼッケン3番は何秒台で走ってんだ って聞いてんだよ。首位じゃねえよ。'
    ];
    await feed(h, [car(0, 7), car(3, 3, { ll: 114.321 }), car(4, 44, { ll: 102.5 })]);
    for (const text of questions) {
      const r = await ask(h, text);
      ck('Q-1 原文は車番3の確定周の秒台を即答', /3番の直近は1分54秒台/.test(r.text) && !/首位|1:42/.test(r.text) && r.chatCalls === 0, r);
    }
    await feed(h, [car(0, 7), car(3, 88, { ll: 114.321 }), car(4, 3, { ll: null })]);
    const missing = await ask(h, questions[0]);
    ck('Q-1 車両枠が変わって未計測なら他車の記録を使わない', /3番のラップタイムはまだ取得できない/.test(missing.text) && missing.chatCalls === 0, missing);
    const lookup = require('./desktop/car-lookup');
    ck('Q-1 実際の訂正をタイム照会に変えない', lookup.parse('3番の何秒台って答えは違う。訂正して。') === null);
    const leader = await ask(h, 'クラス首位までは何秒差？');
    ck('Q-1 首位との差は従来の経路', /クラス首位/.test(leader.text) && !/3番/.test(leader.text) && leader.chatCalls === 0, leader);
  }
  // 1 直近周：確定周(lc)のタイムを、車番で答える。LLMへは回さない。
  {
    const h = await boot();
    await feed(h, [car(0, 7), car(3, 15, { lc: 7, ll: 108.234, cp: 3 }), car(4, 44, { lc: 7, ll: 109.5, cp: 4 })]);
    const r = await ask(h, '15番の直近のラップは？');
    ck('C1 車番指定で直近周のタイムと完了周を答える（LLMへ回さない）', /15番/.test(r.text) && /1:48\.2/.test(r.text) && /7周/.test(r.text) && r.chatCalls === 0, r);
    const r2 = await ask(h, '#15の最近のラップタイムは？');
    ck('C1b 「#15」の言い方でも同じ車に解決する', /15番/.test(r2.text) && /1:48\.2/.test(r2.text) && r2.chatCalls === 0, r2);
    const r3 = await ask(h, '15号車の直近ラップを教えて');
    ck('C1c 「15号車」の言い方でも同じ車に解決する', /1:48\.2/.test(r3.text) && r3.chatCalls === 0, r3);
    // 追質問：別の車番だけ言い直す
    const r4 = await ask(h, 'じゃあ44番は？');
    ck('C2 追質問は直前の話題（直近周）を引き継ぎ、別車番に答える', /44番/.test(r4.text) && /1:49\.5/.test(r4.text) && r4.chatCalls === 0, r4);
    h.dom.window.close();
  }
  // 3 同一車の完了周の固定：周回中のsnapshotや無関係なGAP／燃料更新で答えが変わらず、捨てられない。次の完了周で更新される。
  {
    const h = await boot();
    await feed(h, [car(0, 7), car(3, 15, { lc: 7, ll: 108.234, l: 8, d: 0.2 })]);
    const a = await ask(h, '15番の直近のラップは？');
    await feed(h, [car(0, 7), car(3, 15, { lc: 7, ll: 108.234, l: 8, d: 0.7 })]);
    await h.live({ type: 'telemetry_live', lap: 8, laps_total: 40, fuel: 38.5, session_type: 'Race', on_track: true, on_pit_road: false, position: 5, class_position: 3, gap_ahead: 1.4, gap_behind: 4.0 }, { race: RACE, driver: 7, session: 2, lap: 8, fuel: 38.5, frame: 102 });
    const b = await ask(h, '15番の直近のラップは？');
    ck('C3 周回中のsnapshotや無関係なGAP／燃料更新があっても、同じ完了周の答えは変わらない', a.text && a.text === b.text && /1:48\.2/.test(b.text) && /7周/.test(b.text), { a, b });
    await feed(h, [car(0, 7), car(3, 15, { lc: 8, ll: 107.9, l: 9, d: 0.1 })]);
    const c = await ask(h, '15番の直近のラップは？');
    ck('C3b 次の周を完了したら、新しい周とタイムに更新される', /1:47\.9/.test(c.text) && /8周/.test(c.text), c);
    h.dom.window.close();
  }
  // 4 平均：観測できた完了周だけで、母数を添える。足りない時は平均を作らない。
  {
    const h = await boot();
    await feed(h, [car(0, 7), car(3, 15, { lc: 5, ll: 110.0 })]);
    const one = await ask(h, '15番の平均ラップは？');
    ck('C4 観測が1周だけの時は平均を作らず、母数を言う', /15番/.test(one.text) && /1周/.test(one.text) && !/平均は?1:/.test(one.text) && one.chatCalls === 0, one);
    await feed(h, [car(0, 7), car(3, 15, { lc: 6, ll: 108.0 })]);
    await feed(h, [car(0, 7), car(3, 15, { lc: 7, ll: 109.0 })]);
    const avg = await ask(h, '15番の平均ラップは？');
    ck('C4b 観測した3周の平均（1:49.0）と母数3周を答える', /1:49\.0/.test(avg.text) && /3周/.test(avg.text) && avg.chatCalls === 0, avg);
    await feed(h, [car(0, 7), car(3, 15, { lc: 7, ll: 109.0 })]);
    const same = await ask(h, '15番の平均ラップは？');
    ck('C4c 同じ周の再受信で母数を増やさない', !!avg.text && same.text === avg.text, { avg, same });
    await feed(h, [car(0, 7), car(3, 15, { lc: 9, ll: 100.0 })]);
    const gap = await ask(h, '15番の平均ラップは？');
    ck('C4d 周が飛んだ（見ていない周がある）時は、その周を平均に入れず母数は観測分のまま', /3周|4周/.test(gap.text) && !/9周分/.test(gap.text), gap);
    h.dom.window.close();
  }
  // 5 クラス順位
  {
    const h = await boot();
    await feed(h, [car(0, 7, { cp: 5, p: 9 }), car(3, 15, { cp: 3, p: 6 })]);
    const r = await ask(h, '15番は今クラス何位？');
    ck('C5 車番指定のクラス順位は、snapshotのcpで答える', /15番/.test(r.text) && /クラス3位|クラスP3|P3/.test(r.text) && r.chatCalls === 0, r);
    const own = await ask(h, '今クラス何位？');
    ck('C5b 車番なしの従来の順位質問は従来どおり自車の順位', /P3|3/.test(own.text) && !/15番/.test(own.text), own);
    h.dom.window.close();
  }
  // 6 未知車・欠損
  {
    const h = await boot();
    await feed(h, [car(0, 7), car(3, 15, { ll: null, lc: 7 }), car(5, 77, { st: 'out', p: null, cp: null, l: null, lc: null, d: null, ll: null, pit: null })]);
    const un = await ask(h, '99番の直近のラップは？');
    ck('C6 いない車番は「見つからない」と言い、数を作らない', /99番/.test(un.text) && /見つから|取得できない|分からない/.test(un.text) && !/\d:\d\d/.test(un.text) && un.chatCalls === 0, un);
    const miss = await ask(h, '15番の直近のラップは？');
    ck('C6b タイム未取得の車は未取得と言い、前の値や別の車の値を使わない', /15番/.test(miss.text) && /取得できない|未取得|まだ/.test(miss.text) && !/\d:\d\d/.test(miss.text), miss);
    const gone = await ask(h, '77番の直近のラップは？');
    ck('C6c 退出した車は、退出中と分かる言い方にして数を言わない', /77番/.test(gone.text) && /いない|退出|走っていない|見つから/.test(gone.text) && !/\d:\d\d/.test(gone.text), gone);
    h.dom.window.close();
  }
  // 7 session切替：別sessionのsnapshotは使わず、古いsessionの値を言わない
  {
    const h = await boot();
    await feed(h, [car(0, 7), car(3, 15, { lc: 7, ll: 108.234 })]);
    await feed(h, [car(0, 7), car(3, 15, { lc: 2, ll: 120.0 })], { session: 3 });
    const r = await ask(h, '15番の直近のラップは？');
    ck('C7 現sessionと違うsnapshotの値は使わない（古い／別sessionの値を言わない）', !/2:00|1:60/.test(r.text) && (/1:48\.2/.test(r.text) || /取得できない|見つから|古い|確認できない/.test(r.text)), r);
    h.dom.window.close();
  }
  // 8 snapshotが無い／古い
  {
    const h = await boot();
    const r = await ask(h, '15番の直近のラップは？');
    ck('C8 全車snapshotが無い時は、取得できないと言い、LLMに推測させない', /取得できない|確認できない|見えない/.test(r.text) && r.chatCalls === 0, r);
    h.dom.window.close();
  }
  // 9 報告や無関係な発言は奪わない（会話へ回す）
  {
    const h = await boot();
    await feed(h, [car(0, 7), car(3, 13, { lc: 7, ll: 108.234 })]);
    for (const t of ['13番はさっきのピットでタイヤ交換したよ', '13番が前にいる', '13番を抜きたい', '3番手まで上がった']) {
      const r = await ask(h, t);
      ck('C9 報告・無関係な発言は車番問い合わせにしない: ' + t, r.chatCalls === 1 && !/1:48/.test(r.text), r);
    }
    h.dom.window.close();
  }
  // 10 実走#15（Monza sub90622729）のDriver音声の認識結果そのまま。期待値は投入した同一sessionのsnapshotだけから決める。
  {
    const h = await boot();
    for (const [lc, mine, theirs] of [[5, 107.0, 110.0], [6, 106.0, 108.0], [7, 107.5, 108.234]])
      await feed(h, [car(0, 7, { lc, ll: mine, cp: 5 }), car(3, 15, { lc, ll: theirs, cp: 3 })]);
    const q1 = 'ナンバー15番のラップタイムってわかる？どのくらいで走ってる？お料理タイム遅いんじゃないかな？';
    const q1ok = 'ナンバー15番のラップタイムってわかる？どのくらいで走ってる？俺よりタイム遅いんじゃないかな？';
    for (const [label, q] of [['誤認識のまま', q1], ['Owner訂正（俺より）', q1ok]]) {
      const r = await ask(h, q);
      ck(`C10a #15原文1（${label}）：車番15を維持し、確定ラップ（7周・1:48.2）と自車との差（0.7秒遅い）を答える`,
        /15番/.test(r.text) && /1:48\.2/.test(r.text) && /7周/.test(r.text) && /1:47\.5/.test(r.text) && /0\.7秒遅い/.test(r.text) && r.chatCalls === 0, r);
    }
    const r2 = await ask(h, 'ゼッケン15番の車はラップタイム 平均 どのくらいで走ってる？');
    ck('C10b #15原文2：観測3周の平均（1:48.7）と母数3周を答える（自車の値や順位にしない）', /15番/.test(r2.text) && /1:48\.7/.test(r2.text) && /3周/.test(r2.text) && !/クラスP/.test(r2.text) && r2.chatCalls === 0, r2);
    const r3 = await ask(h, 'ゼッケン15番は何番手にいる？');
    ck('C10c #15原文3：15番の「その時点のクラス順位」（P3）を答える。自車（P5）ではない', /15番/.test(r3.text) && /クラスP3/.test(r3.text) && !/P5/.test(r3.text) && r3.chatCalls === 0, r3);
    const r4 = await ask(h, 'ゼッケン15番は現在何番で？');
    ck('C10d #15原文4：同じく15番のクラス順位（P3）', /15番/.test(r4.text) && /クラスP3/.test(r4.text) && !/P5/.test(r4.text) && r4.chatCalls === 0, r4);
    // 順位は当時のsnapshotに追従（最終順位を使わない）
    await feed(h, [car(0, 7, { lc: 8, ll: 107.0, cp: 5 }), car(3, 15, { lc: 8, ll: 108.0, cp: 2 })]);
    const r5 = await ask(h, 'ゼッケン15番は何番手にいる？');
    ck('C10e 順位は投入した最新のsnapshotのクラス順位（P2）に追従する', /クラスP2/.test(r5.text), r5);
    h.dom.window.close();
  }
  // 11 自車の確定ラップが無い時は、比較を作らない
  {
    const h = await boot();
    await feed(h, [car(0, 7, { lc: 7, ll: null }), car(3, 15, { lc: 7, ll: 108.234 })]);
    const r = await ask(h, 'ナンバー15番のラップタイムってわかる？俺よりタイム遅いんじゃないかな？');
    ck('C11 自車の確定ラップが無い時は、15番の値だけ答え、遅い／速いと言わない', /1:48\.2/.test(r.text) && !/秒遅い|秒速い/.test(r.text) && /比較/.test(r.text) && r.chatCalls === 0, r);
    h.dom.window.close();
  }
  // 12 車番入りの本物の異議は、従来どおり異議として扱う（問い合わせにしない）
  {
    const h = await boot();
    await feed(h, [car(0, 7), car(3, 15, { lc: 7, ll: 108.234 })]);
    const before = h.diag(/DISPUTE_/).length;
    const r = await ask(h, '15番のあのラップ、さっきの違うよ');
    const r2 = await ask(h, 'いや、15番のラップは間違ってるでしょ？');
    ck('C12 車番入りの異議は問い合わせにせず、異議の経路に入る（15番の値を言い直さない）', !/1:48\.2/.test(r.text + r2.text) && h.diag(/DISPUTE_/).length > before, { r, r2, disp: h.diag(/DISPUTE_/).slice(before) });
    h.dom.window.close();
  }
  // 13 自車の車番を言われた時は、自車として答える
  {
    const h = await boot();
    await feed(h, [car(0, 15, { lc: 7, ll: 107.5, cp: 5 }), car(3, 44, { lc: 7, ll: 108.234, cp: 3 })]);
    const r = await ask(h, '15番の直近のラップは？');
    ck('C13 自車の車番は「自車」として、自車の確定ラップで答える（他車の経路の値にしない）', /自車/.test(r.text) && /1:47\.5/.test(r.text) && !/遅い|速い/.test(r.text) && r.chatCalls === 0, r);
    const p = await ask(h, '15番は何番手にいる？');
    ck('C13b 自車の車番の順位は自車のクラス順位（P5）', /自車/.test(p.text) && /クラスP5/.test(p.text), p);
    h.dom.window.close();
  }
  // 14 車番語を含むだけの既存の質問は奪わない（LLMまたは従来の経路へ回る）
  {
    const h = await boot();
    await feed(h, [car(0, 7), car(3, 15, { lc: 7, ll: 108.234 }), car(4, 1, { lc: 7, ll: 109.0 }), car(5, 3, { lc: 7, ll: 109.5 })]);
    for (const t of ['15周目で給油する？', '3番手のタイヤは？', '15番のGAPは？', '1番コーナーのラップタイムは？', '15番ピットに入る？', '15周目のラップタイム教えて', 'あと3周でガソリン足りる？', '3番目のピットに入る？', '15番を抜くにはどうする？', '15番はピットに入ったよ']) {
      const r = await ask(h, t);
      ck('C14 既存の質問を車番問い合わせにしない: ' + t, !/15番の直近|15番の平均|15番はクラス|1番の直近|3番の直近/.test(r.text), r);
    }
    h.dom.window.close();
  }
  // 15 質問と違う量を答えない（独立検査 R-1／R-2）：タイム差・ベスト・ファステスト・予選・ラップ数は車番問い合わせにしない
  {
    const h = await boot();
    await feed(h, [car(0, 7), car(3, 15, { lc: 7, ll: 108.234 })]);
    for (const t of ['15番とのタイム差は？', '15番にどれくらいタイム差ある？', '15番のベストラップは？', '15番のファステストタイムは？', '15番の予選タイムは？', '15番のラップ数は？', '15番のギャップは？', '15番のベストタイムとの差は？']) {
      const r = await ask(h, t);
      ck('C15 別の量の質問を車番問い合わせにしない: ' + t, !/15番の直近|15番の平均|15番はクラス/.test(r.text), r);
    }
    const ok = await ask(h, '15番の直近のラップタイムは？');
    ck('C15b 直近周の質問は従来どおり答える', /1:48\.2/.test(ok.text), ok);
    h.dom.window.close();
  }
  // 16 クラス語の表記揺れ（Owner指定）：GDP／gdp／ジーディーピー→GTP。車両・接近の文脈だけ。原文は診断ログに残す。
  {
    const h = await boot();
    await feed(h, [car(0, 7), car(3, 15, { lc: 7, ll: 108.234 })]);
    for (const [say, wantGtp] of [['GDPが後ろから来てる', true], ['次のgdpが1.0秒の以内に入ってるよ', true], ['ジーディーピーが詰めてきてる', true], ['GTPが後ろから来てる', true], ['gtpが接近してる', true],
      ['GDPが3年連続で成長した', false], ['gdpって何の略？', false], ['日本のGDPは円安で伸びた', false]]) {
      await h.say(say); await h.sleep(60);
      const u = JSON.parse(h.w.eval('JSON.stringify(__usr)')).pop() || '';
      const ok = wantGtp ? /GTP/.test(u) && !/GDP|gdp|ジーディーピー/.test(u) : u === say;
      ck('C16 クラス語の表記揺れ: ' + say + (wantGtp ? ' → GTPとして渡す' : ' → 変えない'), ok, { say, shown: JSON.parse(h.w.eval('JSON.stringify(__usr)')).pop() });
    }
    const diag = h.diag(/STT_CLASS_NORMALIZED/);
    ck('C16b 原文は診断ログに残る（再現用）', diag.some(t => /GDP/.test(t) && /GTP/.test(t)) , diag);
    const nonum = await ask(h, 'GTPの直近のラップは？');
    ck('C16c クラス語だけで車が特定できない質問に、数値を作らない', !/\d:\d\d\.\d/.test(nonum.text), nonum);
    h.dom.window.close();
  }
  console.log(`\n${pass} passed / ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(2); });
