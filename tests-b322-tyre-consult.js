#!/usr/bin/env node
'use strict';
// 322（321実走ケース）：タイヤ交換の相談が、天候の照会や直前発話への訂正に流れない。
const H = require('./tests-fullrenderer-harness.js');
const T = require('./desktop/tyre-consult.js');
const D = require('./desktop/dispute-detector.js');
let pass = 0, fail = 0;
const ck = (n, ok, d) => { console.log((ok ? '✅ ' : '❌ ') + n + (ok ? '' : ' -> ' + JSON.stringify(d === undefined ? null : d).slice(0, 500))); ok ? pass++ : fail++; };

const consult = ['雨が降ってきたけどタイヤ交換した方がいい？', 'タイヤ交換した方がいいんじゃないかな？', '雨だけどタイヤ交換はまだいらないよね？', 'ウェットに替えた方がいいかな', 'タイヤ交換は雨が強くなってからで合ってる？', '雨が降ってきてるからタイヤ交換を相談したい', 'Should we change tyres now? It is raining.', 'when should I switch to wets?'];
const notConsult = ['いや、タイヤ交換はいらないよ', '違う、ウェットじゃなくてドライのままだよ', 'いまの天気は？', '路面温度は？', 'タイヤを大事にして', '雨は止んだ', 'that is wrong, no tyre change'];
ck('U1 相談の言い方はすべて相談と判定する', consult.every(t => T.isTyreChangeConsultation(t)), consult.filter(t => !T.isTyreChangeConsultation(t)));
ck('U2 明示的な訂正・天候照会・走りの話は相談にしない', notConsult.every(t => !T.isTyreChangeConsultation(t)), notConsult.filter(t => T.isTyreChangeConsultation(t)));
ck('U3 訂正検出器：相談は訂正にしない／明示的な訂正は訂正のまま', consult.every(t => D.detect(t, { lunaTurns: [{ text: '雨のタイヤは様子を見よう。', at: 1, turn_id: 't1' }], at: 5 }) === null)
  && D.detect('いや、タイヤ交換はいらないよ', { lunaTurns: [{ text: 'タイヤ交換を準備しよう。', at: 1, turn_id: 't1' }], at: 5 }) !== null);

(async () => {
  const h = H.boot({ root: __dirname, localStorage: { pw_auth_user: { id: 'u1' }, pw_auth_token: 'tok-u1' }, user: { id: 'u1', isMember: true, displayName: 'T' } });
  await h.sleep(300);
  h.enterRace({ race: 'sub:1', track: 'Monza', car: 'Mercedes-AMG GT3 2020' }); h.set('voiceOn', false);
  await h.live({ lap: 8, fuel: 30, lap_dist_pct: 0.3, session_type: 'Race', session_num: 2, cust_id: 7, weather: { track_temp_c: 24, air_temp_c: 18, track_wetness_code: 3, precipitation_pct: 40 } }, { race: 'sub:1', lap: 8 });
  const ask = async text => {
    const f0 = h.state.fetches.length, r0 = h.state.router.handled.length, m0 = Number(h.ev('messages.length'));
    await h.say(text); await h.sleep(250);
    const chat = h.state.fetches.slice(f0).filter(x => /\/api\/chat/.test(x.url));
    const reply = JSON.parse(h.ev('JSON.stringify(messages.slice(' + m0 + ').filter(m=>m.role==="assistant").map(m=>String(m.content)))')).join(' ');
    return { chat, routed: h.state.router.handled.slice(r0), reply, body: chat.length ? JSON.parse(chat[chat.length - 1].init.body) : null };
  };
  let bad = [];
  for (const t of consult.filter(x => /[぀-ヿ一-鿿]/.test(x))) {
    const r = await ask(t);
    if (r.chat.length !== 1 || r.routed.includes('weather_status') || /取り消す/.test(r.reply) || /路面24/.test(r.reply)) bad.push({ t, routed: r.routed, reply: r.reply, chat: r.chat.length });
  }
  ck('R1 実renderer：タイヤ交換の相談は会話（戦略相談）へ届き、天候読み上げや「取り消す」にならない', bad.length === 0, bad);
  const r2 = await ask('今のうちにタイヤを替えるべきかな？');
  ck('R2 実renderer：相談の要求に現在の天候（路面ウェット度）が付いている', !!r2.body && r2.body.liveData && r2.body.liveData.weather && r2.body.liveData.weather.track_wetness_code === 3, r2.body && r2.body.liveData && r2.body.liveData.weather);
  const w = await ask('いまの天気は？');
  ck('R3 実renderer：単なる天候の質問は従来どおり即答（会話へ回さない）', w.routed.includes('weather_status') && /路面24\.0℃/.test(w.reply) && w.chat.length === 0, w);
  const c = await ask('いや、タイヤ交換はいらないよ');
  ck('R4 実renderer：明示的な訂正は従来どおり訂正として扱う', /取り消す/.test(c.reply) && c.chat.length === 0, c);
  console.log(`B322 tyre consult: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
