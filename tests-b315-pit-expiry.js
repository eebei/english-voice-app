#!/usr/bin/env node
'use strict';
// Build 315：給油を確認したら、給油前の残量で作った待機中の停止案・燃料の音声を鳴らさない（実rendererの待ち行列）。
const H = require('./tests-fullrenderer-harness.js');
let pass = 0, fail = 0;
const check = (label, ok, detail) => {
  (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + label + (ok || detail === undefined ? '' : '  -> ' + JSON.stringify(detail)));
  ok ? pass++ : fail++;
};
const OLD = ['initial_strategy_plans', 'strategy_plan_decision', 'strategy_plan_box_call', 'bridge_strategy_proposal',
  'canonical_strategy_briefing', 'fuel_strategy_warning', 'fuel_warning', 'fuel_margin_hold', 'fuel_strategy_safe'];

// 待ち行列は短いので、種類ごとに1件ずつ待たせて確かめる。
async function run(kind, fuelAfter) {
  const h = H.boot({});
  await h.sleep(300);
  h.enterRace({ track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020' });
  h.w.eval("speak('先に再生中の一言。',{prio:SPEAK_PRIO.P2_PROCEDURE,kind:'filler_now'})");
  await h.sleep(50);
  h.w.eval(`speak('待機中の案内。',{prio:SPEAK_PRIO.P3_STRATEGY,kind:${JSON.stringify(kind)},dedupeKey:'q'})`);
  const queued = h.w.eval('speakQueue.map(q=>q.kind)').includes(kind);
  const pit = (on, fuel) => h.w.eval(`observeOwnPitCompletion({on_pit_road:${on},fuel:${fuel},lap:14})`);
  pit(false, 5.0); for (let i = 0; i < 4; i++) pit(true, 5.0); pit(false, fuelAfter);
  const left = h.w.eval('speakQueue.map(q=>q.kind)').includes(kind);
  h.dom.window.close();
  return { queued, left };
}

(async () => {
  for (const kind of OLD) {
    const r = await run(kind, 26.8);
    check(`給油を確認したら待機中の ${kind} は鳴らさない`, r.queued && !r.left, r);
  }
  const other = await run('multiclass_note', 26.8);
  check('燃料と関係の無い待機音声は残る', other.queued && other.left, other);
  const pass1 = await run('strategy_plan_decision', 4.9);
  check('給油の無い通過では捨てない', pass1.queued && pass1.left, pass1);
  const h = H.boot({});
  await h.sleep(300);
  h.enterRace({ track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020' });
  const text = h.w.eval(`(()=>{fuelWindowInputs=()=>({fuel_l:26.65,burn_l:3.623,crossings:7,crossings_upper:null,lap_dist_pct:0.07});
    spontaneousMuted=()=>false;const pit=(on,fuel)=>observeOwnPitCompletion({on_pit_road:on,fuel,lap:14});
    pit(false,5.0);for(let i=0;i<4;i++)pit(true,5.0);pit(false,26.65);
    const said=[];const o=speak;speak=(t,x)=>{said.push(t)};maybePostPitFuelUpdate({on_pit_road:false,on_track:true,lap:14});speak=o;return said.join('\\n');})()`);
  h.dom.window.close();
  check('給油直後の一言は追加量とゴール時の余裕を言い、再停止を言わない',
    /約21\.6L入れて給油完了/.test(text) && /余裕は約1\.5L/.test(text) && !/もう一度入る必要/.test(text), text);
  // リーダー基準が無い間も、暫定の周回数で給油直後の結論を話す。確定後は判定が変わった時だけ言い直す。
  const post = async (confirmed) => {
    const p = H.boot({});
    await p.sleep(300);
    p.enterRace({ track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020' });
    const out = p.w.eval(`(()=>{let fi={fuel_l:26.65,burn_l:3.623,crossings:null,crossings_upper:null,lap_dist_pct:0.07};
      fuelWindowInputs=()=>fi;currentCanonicalStrategyLive=l=>({...l,fuel_strategy:{provisional:true,provisional_crossings:[7,8]}});
      spontaneousMuted=()=>false;const pit=(on,fuel)=>observeOwnPitCompletion({on_pit_road:on,fuel,lap:16});
      pit(false,5.0);for(let i=0;i<4;i++)pit(true,5.0);pit(false,26.65);
      const said=[];speak=t=>{said.push(t)};const live={on_pit_road:false,on_track:true,lap:16};
      maybePostPitFuelUpdate(live);maybePostPitFuelUpdate(live);const first=said.length;
      fi={...fi,crossings:${confirmed}};maybePostPitFuelUpdate(live);maybePostPitFuelUpdate(live);
      return JSON.stringify({first,said});})()`);
    p.dom.window.close();
    return JSON.parse(out);
  };
  const same = await post(7);
  check('暫定の周回数で給油直後に一度話し、暫定と伝える', same.first === 1 && /入れて給油完了/.test(same.said[0]) && /周回数はまだ暫定/.test(same.said[0]), same);
  check('確定しても判定が同じなら繰り返さない', same.said.length === 1, same);
  const changed = await post(9);
  check('確定で判定が変わったら一度だけ言い直す', changed.said.length === 2 && /周回数が確定した/.test(changed.said[1]) && /足りない/.test(changed.said[1]) && !/入れて給油完了/.test(changed.said[1]), changed);
  // 取り下げの無線：理由を一度伝え、待機中の停止案内は鳴らさない（実irBridge.onmessage）。
  const w = H.boot({});
  await w.sleep(300);
  w.enterRace({ race: 'sub:3151', track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020' });
  w.w.eval("speak('先に再生中の一言。',{prio:SPEAK_PRIO.P2_PROCEDURE,kind:'filler_now'})");
  await w.sleep(50);
  w.w.eval("speak('次の周に入ろう。',{prio:SPEAK_PRIO.P3_STRATEGY,kind:'strategy_plan_decision',dedupeKey:'old'})");
  await w.bridge({ type: 'radio', trigger: 'repeat_stop_withdrawn', decision_id: 'd1', race_instance_id: 'sub:3151', session_num: 2, message: 'The extra stop plan is withdrawn.' });
  await w.sleep(100);
  const queue = w.w.eval('speakQueue.map(q=>q.kind+":"+q.text)').join('|');
  check('再停止案の取り下げを話し、待機中の停止案内は捨てる', /再ピット案は取り下げる/.test(queue) && !/次の周に入ろう/.test(queue), { queue, diag: w.diag(/REPEAT_STOP|radio/i).slice(-5) });
  w.dom.window.close();
  console.log(`\n=== b315 pit expiry: ${pass} passed, ${fail} failed ===`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
