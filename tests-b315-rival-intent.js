#!/usr/bin/env node
'use strict';
// Build 315 §24.19前半：近い相手の停止時期の傾きを観測から更新し、変化した時だけ一言、聞かれたら答える。結果は予想と一緒に残す。
const H = require('./tests-fullrenderer-harness.js');
const U = require('./desktop/undercut-forecast.js');
const F = require('./desktop/field-snapshot.js');
const M = require('./desktop/rival-intent.js');
let pass = 0, fail = 0;
const check = (label, ok, detail) => {
  (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + label + (ok || detail === undefined ? '' : '  -> ' + JSON.stringify(detail)));
  ok ? pass++ : fail++;
};
let seq = 0;
function snap({ t, cars, own = 0, race = 'sub:SYN', session = 2 }) {
  const rows = cars.map(c => c.st === 'out' || c.gone
    ? { i: c.i, no: c.no || String(c.i), c: c.c || 1, r: 'car', p: null, cp: null, l: null, lc: null, d: null, f2: null, est: null, ll: null, pit: null, s: -1, st: 'out' }
    : { i: c.i, no: c.no || String(c.i), c: c.c || 1, r: 'car', p: c.p ?? null, cp: null, l: Math.floor(c.prog), lc: Math.floor(c.prog) - 1, d: Math.round((c.prog - Math.floor(c.prog)) * 1e5) / 1e5, f2: 0, est: 0, ll: c.ll ?? null, pit: c.pit ? 1 : 0, s: c.pit ? 1 : 3, st: 'ok' });
  const ob = rows.filter(r => r.st === 'ok').length;
  const s = { type: 'field_snapshot', schema_version: 1, seq: ++seq, race_instance_id: race, session_num: session, bridge_process_epoch: 'e1', source_frame_sequence: seq, session_time_s: t, observed_at: 1.8e9 + t,
    player_car_idx: own, roster_session_num: session, roster_update: 1, generation: 1, gen: 'consistent', ok: true, sample_interval_s: 1.0,
    counts: { target: rows.length, observed: ob, departed: rows.length - ob, missing: 0, other: 0 }, events: [], cars: rows };
  const why = F.check(s); if (why) throw new Error('synthetic snapshot invalid: ' + why);
  return s;
}
// 自車0（P前後）。後ろに #4（遅い）と、その直後に詰まった速い #3。前に独走の #5。
function field(lap, { held = true, aheadPitted = false, pit3 = false, race = 'sub:SYN', at } = {}) {
  const base = lap + 0.5;
  const s = snap({ t: lap * 100, race, cars: [
    { i: 0, prog: base, ll: 100 }, { i: 5, prog: base + 0.1, ll: 100 },
    aheadPitted ? { i: 4, prog: base - 0.3, ll: 101, pit: true } : { i: 4, prog: base - 0.03, ll: 101 },
    { i: 3, prog: base - (held ? 0.04 : 0.09), ll: 99.5, pit: pit3 }] });
  if (at) s.observed_at = at;
  return s;
}

function unit() {
  const tr = U.createTracker(), state = M.createState();
  const step = (lap, opts) => { const s = field(lap, opts); tr.update(s); return M.update(state, U.buildView(tr, s, {}), 'sub:SYN|2', lap); };
  const of = (out, no) => out.rivals.find(r => r.no === String(no));
  let out = step(3);
  check('1周詰まっただけでは傾けない', of(out, 3).leaning === 'unknown' && out.changes.length === 0, out);
  check('同じ周は二度数えない', step(3).rivals.length === 0);
  out = step(4);
  check('速いのに2周詰まった相手は早めに傾ける', of(out, 3).leaning === 'early' && of(out, 3).side === 'behind' && out.changes.some(r => r.no === '3'), out);
  check('詰まらせている遅い車は早めにしない', of(out, 4).leaning !== 'early', of(out, 4));
  check('前で独走している相手は急ぐ理由なし', of(out, 5).leaning === 'extend' && of(out, 5).reasons[0] === 'clear_air', of(out, 5));
  check('独走だけの変化は自発の変化にしない', !out.changes.some(r => r.no === '5'), out.changes);
  out = step(5);
  check('同じ傾きは繰り返し知らせない', !out.changes.some(r => r.no === '3'), out.changes);
  out = step(6, { held: false, aheadPitted: true });
  check('前の車がピットに入って空いたら、引っ張る側へ更新する', of(out, 3).leaning === 'extend' && of(out, 3).reasons[0] === 'car_ahead_pitted' && out.changes.some(r => r.no === '3'), out);
  step(7, { held: false, aheadPitted: true, pit3: true });
  const stop = state.outcomes.find(o => o.no === '3');
  check('実際の停止を、直前の予想と並べて残す', !!stop && stop.predicted === 'extend' && stop.seen_stop_own_lap === 7, state.outcomes);
  const tr2 = U.createTracker(), st2 = M.createState();
  const step2 = lap => { const s = field(lap); tr2.update(s); return M.update(st2, U.buildView(tr2, s, {}), 'sub:SYN|2', lap); };
  step2(3);
  check('見えていない周を挟んだら、続けて詰まったと数えない', step2(7).rivals.find(r => r.no === '3').leaning === 'unknown');
  const q = M.question('後ろの車はいつピットに入りそう？');
  check('停止時期の質問を読む', q && q.side === 'behind');
  for (const t of ['後ろが先に入ったらどうする', '燃料は足りる？', '今ピットに入るべき？', 'ピット出口はいつ入る？', 'この前のレースはいつピットに入った？', '前の周いつピットに入った？'])
    check(`別の質問は取らない：${t}`, M.question(t) === null);
  check('前の車の質問は前の車として読む', M.question('前の車はいつピットに入る？')?.side === 'ahead' && M.question('前はそろそろピット入る？')?.side === 'ahead');
  const reply = M.answer([{ no: '4', side: 'behind', leaning: 'unknown', reasons: [] }, { no: '3', side: 'behind', leaning: 'early', reasons: [] }], { side: null, no: '3' }, 'jp');
  check('番号で聞かれた車を答え、確定でないと言う', /後ろの#3/.test(reply) && /早め/.test(reply) && /確定ではない/.test(reply) && !/[%％]/.test(reply), reply);
  check('見えていない車は推測しない', /言えない/.test(M.answer([], { side: 'ahead', no: null }, 'jp')));
}

async function e2e() {
  const h = H.boot({ chat: () => ({ text: '了解。' }) });
  await h.sleep(300);
  h.enterRace({ race: 'sub:900', cust: 7, track: 'Okayama', car: 'Audi R8 LMS GT3' });
  h.set('iracingLive', true);
  const run = (lap, opts, mute = false) => {
    const s = field(lap, { ...opts, race: 'sub:900', at: Date.now() / 1000 });
    return h.w.eval(`(()=>{spontaneousMuted=()=>${mute};postServiceRepitSuppressed=()=>null;isSessionEndingLifecycle=()=>false;selMode='race';
      const s=${JSON.stringify(s)};const r=fieldSnapshotReceiver.receive(s);if(r&&r.accepted)undercutTracker.update(s);
      const live={race_instance_id:'sub:900',session_num:2,lap:${lap},on_track:true,on_pit_road:false};
      const said=[];const o=speak;speak=(t,x)=>{if(x&&x.kind==='rival_intent')said.push(t)};maybeRivalIntent(live);maybeRivalIntent(live);speak=o;return said.join('\\n')})()`);
  };
  const a = run(3), b = run(4), c = run(5);
  check('実renderer：傾きが変わった周に一度だけ短く言う', a === '' && /後ろの#3は前より速いのに詰まってる/.test(b) && b.split('\n').length === 1 && c === '', { a, b, c });
  h.set('lastTelemetry', { cust_id: 7, race_instance_id: 'sub:900', session_num: 2, lap: 5 });
  const chats = h.state.chats.length;
  await h.say('後ろの車はいつピットに入りそう？');
  await h.sleep(200);
  const said = h.diag(/\[LunaJP\]/).join('\n');
  check('実入口：停止時期の質問に端末内で答える', /後ろの#4|後ろの#3/.test(said) && /確定ではない/.test(said) && h.state.chats.length === chats, said);
  const muted = run(6, { held: false, aheadPitted: true }, true);
  check('停止依頼中は自発で言わない', muted === '', muted);
  run(7, { held: false, aheadPitted: true, pit3: true });
  const rows = JSON.parse(h.w.eval("localStorage.getItem('pw_rival_intent_outcomes_v1')") || '[]');
  check('予想と実際の停止を保存する', rows.some(r => r.no === '3' && r.predicted === 'extend'), rows);
  h.dom.window.close();
}

(async () => {
  unit();
  await e2e();
  console.log(`\n=== b315 rival intent: ${pass} passed, ${fail} failed ===`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
