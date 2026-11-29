#!/usr/bin/env node
'use strict';
// B314 監督 2026-11-29：左右の反射の遅れ。固定の文の音声を保存して再利用し、再生直前にも古いイベントを捨てる。
//   実renderer全体。TTSは代替（遅延を注入）、時刻は実時計。実音声・実機の遅れは未測定。
const H = require('./tests-fullrenderer-harness.js');
let pass = 0, fail = 0;
const ck = (n, ok, d) => { (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + n + (ok ? '' : ' -> ' + JSON.stringify(d === undefined ? null : d).slice(0, 700))); ok ? pass++ : fail++; };
(async () => {
  let delay = 0;
  const tts = async (url, init, state, resp) => { await new Promise(r => setTimeout(r, delay)); return resp(200, { 'content-type': 'application/json' }, JSON.stringify({ audioContent: 'AUDIO' + state.tts.length })); };
  const h = H.boot({ tts }); await h.sleep(300);
  h.enterRace({}); h.set('voiceOn', true);
  const side = async (s, ageMs = 0) => { h.raceSnap({ race: 'sub:2002' }); await h.bridge({ type: 'radio', trigger: 'side_by_side', side: s, prio: 0, source_timestamp: (Date.now() - ageMs) / 1000, car_left_right: s === 'left' ? 2 : 3, message: 'Car ' + s + '.' }); };
  const settle = async () => { for (let i = 0; i < 6; i++) { await h.sleep(80); for (const a of h.state.audios) { try { a.finish(); } catch (e) {} } } };
  const lat = () => h.diag(/^\[SPEECH_LATENCY\]/).map(t => JSON.parse(t.slice(t.indexOf('] ') + 2))).filter(p => p.kind === 'side_by_side' && p.state === 'play_started');
  const finals = () => h.diag(/UTTERANCE_FINAL/).filter(t => /kind=side_by_side/.test(t));
  await side('right'); await settle();
  const first = h.state.tts.length;
  ck('A1 初回は音声を取得して再生し、観測からの時間を記録する', first === 1 && lat().length === 1 && lat()[0].audio_cached === false && Number.isFinite(lat()[0].since_observed_ms), { n: first, lat: lat() });
  await h.sleep(300); await side('right'); await settle();
  ck('A2 2回目の同じ反射は通信せず保存した音声で再生する', h.state.tts.length === first && lat().length === 2 && lat()[1].audio_cached === true, { n: h.state.tts.length, lat: lat() });
  await h.sleep(300); await side('left'); await settle();
  ck('A3 別の側は別の音声（左右を取り違えない）', h.state.tts.length === first + 1 && h.state.audios.length >= 3 && lat()[2].audio_cached === false, { n: h.state.tts.length });
  const keys = h.json('pw_reflex_audio_v1') || [];
  ck('A4 保存は反射の固定文だけ（声・言語・文を鍵にする）', keys.length === 2 && keys.every(e => /車/.test(e.k) && /ja/i.test(e.k)), keys.map(e => e.k));
  const t1 = h.state.tts.length; await h.sleep(300); h.w.eval("speak('燃料は足りる。',{prio:2,kind:'reply'})"); await settle(); await h.sleep(200); h.w.eval("speak('燃料は足りる。',{prio:2,kind:'reply'})"); await settle();
  ck('A5 反射以外の発話は保存しない（毎回取得する）', h.state.tts.length === t1 + 2 && (h.json('pw_reflex_audio_v1') || []).length === 2, h.state.tts.length - t1);
  const played = () => lat().length;
  await h.sleep(300); const p0 = played(); await side('right', 5000); await settle();
  ck('A6 観測が古い（期限切れ）反射は、保存した音声があっても流さない', played() === p0, finals().slice(-2));
  // 取得に時間がかかる初回：期限（3秒）を過ぎたら流さない
  h.w.localStorage.removeItem('pw_reflex_audio_v1'); delay = 3400;
  await h.sleep(300); const p1 = played(); await side('right'); await h.sleep(4000); await settle();
  ck('A7 音声の取得中に期限が切れた反射は、届いても流さない', played() === p1 && finals().some(t => /stale_precondition/.test(t)), finals().slice(-3));
  delay = 0;
  // 保存先が壊れていても、通常どおり取得して流す
  h.w.localStorage.setItem('pw_reflex_audio_v1', '{broken'); await h.sleep(300); const p2 = played(), t2 = h.state.tts.length; await side('left'); await settle();
  ck('A8 保存が壊れていても取得して流す', played() === p2 + 1 && h.state.tts.length === t2 + 1, { played: played() - p2 });
  ck('A9 実行中に例外なし', h.state.errors.length === 0, h.state.errors.slice(0, 3));
  console.log('\n=== b314 reflex audio: ' + pass + ' passed, ' + fail + ' failed ===');
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error('HARNESS_ERROR', e); process.exit(2); });
