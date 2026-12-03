#!/usr/bin/env node
'use strict';
// Build 315 §24.19後半：給油後に訴えた症状を保存し、次のレースの給油後に一度だけ思い出させる（実renderer経由）。
const H = require('./tests-fullrenderer-harness.js');
const M = require('./desktop/symptom-memory.js');
let pass = 0, fail = 0;
const check = (label, ok, detail) => {
  (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + label + (ok || detail === undefined ? '' : '  -> ' + JSON.stringify(detail)));
  ok ? pass++ : fail++;
};
const DAY = 24 * 3600 * 1000, NOW = Date.parse('2026-12-03T12:00:00Z');
const ID = { ownerRef: 'user:1', custId: 7, track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020', seriesId: 447,
  setupFingerprint: null, raceInstanceId: 'sub:1', trackTempC: 22, wetnessCode: 1 };
const PIT = { completion: 1, exitLap: 14, addedL: 21.8 };

function unit() {
  const pit = { completions: 1, exitLap: 14, lap: 15 };
  const r = M.reportFromDriver('なんだよ。これ アンダーばっか出やがって 本当に よ。この車。', pit);
  check('給油直後の訴えを症状の申告として読む', r && r.kinds.join() === 'understeer' && r.strong && r.link === 'reported_within_laps_of_stop', r);
  for (const text of ['あのアンダーとかあって何だったんだろう？', 'アンダーは出てない、大丈夫', 'アンダーカットされちゃったね', '前回はアンダーがひどかった', 'もしアンダーが出たらどうする', 'この路面は滑るかな', 'アンダー出る？', '燃料は足りる？'])
    check(`申告にしない：${text}`, M.reportFromDriver(text, pit) === null);
  check('給油していなければ記録しない', M.reportFromDriver('アンダーがひどい', { completions: 0, exitLap: null, lap: 3 }) === null);
  check('給油から離れた周の訴えは結び付けない', M.reportFromDriver('アンダーがひどい', { completions: 1, exitLap: 3, lap: 15 }) === null);
  check('本人が給油後と言えば後からでも結び付ける', M.reportFromDriver('給油の後はアンダーがひどくて2、3回コースアウトした', { completions: 1, exitLap: 3, lap: 15 }).offTrack.max === 3);

  let s = M.record([], M.reportFromDriver('給油後に強いアンダーで、コースアウト2、3回した。タイヤが冷えたのかな', pit), ID, PIT, NOW);
  check('原因は仮説のまま、取れていない値は未取得と残す', s.record.cause.claimed === null || s.record.cause.status === 'unconfirmed', s.record);
  s = M.record([], M.reportFromDriver('給油後に強いアンダーで、コースアウト2、3回した。タイヤが冷えてたと思う', pit), ID, PIT, NOW);
  check('申告した原因と未確定を分けて保存する', s.record.cause.claimed === 'cold_tyres' && s.record.cause.status === 'unconfirmed' && s.record.observed.notCaptured.includes('aero_damage'), s.record);
  const next = { ...ID, raceInstanceId: 'sub:2' };
  const found = M.recall(s.store, next, NOW + DAY);
  const line = M.cautionLine(found, 'jp');
  check('次のレースで申告どおりに思い出させる', /強いアンダー/.test(line) && /2〜3回/.test(line) && /確定はしていない/.test(line) && /アウトラップ/.test(line) && !/が原因/.test(line), line);
  for (const [label, id, at] of [['同じレース', ID, NOW + 1000], ['別の本人', { ...next, ownerRef: 'user:2' }, NOW + DAY], ['別のcust', { ...next, custId: 8 }, NOW + DAY],
    ['別の車', { ...next, car: 'BMW M4 GT3' }, NOW + DAY], ['別のコース', { ...next, track: 'Okayama' }, NOW + DAY], ['雨', { ...next, wetnessCode: 4 }, NOW + DAY],
    ['別シリーズ', { ...next, seriesId: 12 }, NOW + DAY], ['期限切れ', next, NOW + 91 * DAY], ['本人不明', { ...next, ownerRef: null }, NOW + DAY]])
    check(`再利用しない：${label}`, M.recall(s.store, id, at) === null);
  check('路温が大きく違えば違いを言う', /路温が違う/.test(M.cautionLine(M.recall(s.store, { ...next, trackTempC: 40 }, NOW + DAY), 'jp')));

  const id = s.record.memory_id;
  let a = M.amend(s.store, id, M.amendment('あれは低温じゃなくて損傷だと思う'), 'sub:2', NOW + DAY);
  check('原因の訂正が次の注意へ反映される', /損傷かも/.test(M.cautionLine(M.recall(a.store, next, NOW + DAY), 'jp')), a.record);
  a = M.amend(s.store, id, M.amendment('回数が違う、1回だった'), 'sub:2', NOW + DAY);
  check('回数の訂正が反映される', /コースアウトが1回/.test(M.cautionLine(M.recall(a.store, next, NOW + DAY), 'jp')), a.record.claim);
  a = M.amend(s.store, id, M.amendment('その記録を消して'), 'sub:2', NOW + DAY);
  check('削除した記録は使わず、本文も残さない', M.recall(a.store, next, NOW + DAY) === null && !JSON.stringify(a.store).includes('アンダー'), a.store);
  check('削除した記録は同じ申告で作り直さない', M.record(a.store, M.reportFromDriver('給油後にアンダー', pit), ID, PIT, NOW).record === null);
  a = M.amend(s.store, id, M.amendment('今回は大丈夫、出てない'), 'sub:2', NOW + DAY);
  const twice = M.amend(a.store, id, { type: 'not_reproduced' }, 'sub:3', NOW + 2 * DAY);
  check('一度出なくても残し、二回続けて出なければ言わなくなる', !!M.recall(a.store, next, NOW + DAY) && M.recall(twice.store, { ...ID, raceInstanceId: 'sub:4' }, NOW + 3 * DAY) === null);
}

async function boot(race) {
  const h = H.boot({ chat: () => ({ text: '了解。' }) });
  await h.sleep(300);
  h.enterRace({ race, cust: 7, track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020' });
  h.w.eval("localStorage.setItem('pw_beta_code','TEST-CODE');currentRaceFinishRecord=()=>null");
  return h;
}
const pitThrough = (h, race, lap) => h.w.eval(`(()=>{const o=(on,fuel)=>observeOwnPitCompletion({race_instance_id:'${race}',on_pit_road:on,fuel,lap:${lap}});o(false,5);for(let i=0;i<4;i++)o(true,5);o(false,26.8);})()`);
const out = (h, race, lap) => h.w.eval(`(()=>{postPitFuel.announcedFor=postPitFuel.pendingFor;selMode='race';spontaneousMuted=()=>false;
  const said=[];const o=speak;speak=(t,x)=>{if(x&&x.kind==='symptom_caution')said.push(t)};
  const live={race_instance_id:'${race}',on_pit_road:false,on_track:true,lap:${lap}};maybeSymptomCaution(live);maybeSymptomCaution(live);speak=o;return said.join('\\n')})()`);

async function e2e() {
  const a = await boot('sub:100');
  pitThrough(a, 'sub:100', 14);
  a.set('lastTelemetry', { cust_id: 7, race_instance_id: 'sub:100', session_num: 2, lap: 15 });
  await a.say('なんだよ。給油後にアンダーばっか出て、コースアウト2、3回した。');
  await a.sleep(200);
  const stored = a.w.eval("localStorage.getItem('pw_symptom_memory_v1')");
  check('実入口の申告が保存される', !!stored && /understeer/.test(stored), stored);
  check('保存したレースの中では思い出させない', out(a, 'sub:100', 14) === '');
  a.dom.window.close();

  const b = await boot('sub:200');
  b.w.eval(`localStorage.setItem('pw_symptom_memory_v1',${JSON.stringify(stored)})`);
  check('給油していない周では言わない', out(b, 'sub:200', 3) === '');
  pitThrough(b, 'sub:200', 12);
  b.set('lastTelemetry', { cust_id: 7, race_instance_id: 'sub:200', session_num: 2, lap: 12 });
  const said = out(b, 'sub:200', 12);
  check('次のレースの給油後アウトラップで一度だけ言う', said.split('\n').length === 1 && /前回ここでは/.test(said) && /2〜3回/.test(said), said);
  const chats = b.state.chats.length;
  await b.say('その記録を消して');
  await b.sleep(200);
  const after = b.w.eval("localStorage.getItem('pw_symptom_memory_v1')");
  check('直後の削除依頼は端末内で処理して記録を消す', /症状の記録を消した/.test(b.diag(/\[LunaJP\]/).join('\n')) && b.state.chats.length === chats && !/understeer/.test(after), after);
  b.dom.window.close();

  const c = await boot('sub:300');
  c.w.eval(`localStorage.setItem('pw_symptom_memory_v1',${JSON.stringify(stored)})`);
  pitThrough(c, 'sub:300', 12);
  check('アウトラップを過ぎたら後から言わない', out(c, 'sub:300', 15) === '' && out(c, 'sub:300', 12) === '');
  c.dom.window.close();
}

(async () => {
  unit();
  await e2e();
  console.log(`\n=== b315 symptom memory: ${pass} passed, ${fail} failed ===`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
