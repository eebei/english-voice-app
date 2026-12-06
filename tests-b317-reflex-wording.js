#!/usr/bin/env node
'use strict';
// 317：GTP／P217の後方接近（multiclass）の発話は、全キャラ（日・英・独）で小数の秒差を読まず、二段階（6秒以内／3秒以内）に固定する。実renderer入口。
const H = require('./tests-fullrenderer-harness.js');
let pass = 0, fail = 0;
const ck = (n, ok, d) => { if (ok) { pass++; console.log('✅ ' + n); } else { fail++; console.error('❌ ' + n + ' -> ' + JSON.stringify(d === undefined ? null : d).slice(0, 500)); } };
const WANT = { LunaJP: [/後方6秒以内/, /後方3秒以内/], HajimeJP: [/後方6秒以内/, /後方3秒以内/], Kanbe: [/後方6秒以内/, /後方3秒以内/], Oishi: [/後方6秒以内/, /後方3秒以内/],
  Luna: [/within 6 seconds behind/, /within 3 seconds behind/], Hajime: [/within 6 seconds behind/, /within 3 seconds behind/], James: [/within 6 seconds behind/, /within 3 seconds behind/],
  Matthias: [/weniger als 6 Sekunden dahinter/, /weniger als 3 Sekunden dahinter/] };
(async () => {
  for (const [ch, [w6, w3]] of Object.entries(WANT)) {
    for (const [stage, delta, w, lim] of [[1, 5.8, w6, 6], [2, 2.8, w3, 3]]) {
      const h = H.boot({ audioPlay: () => new Promise(() => {}) });
      await h.sleep(300);
      h.enterRace({ race: 'sub:r', track: 'Monza', car: 'Porsche 963', carClass: 'GTP' });
      h.set('sel', ch);
      h.ev("globalThis.__sp=[];const _s=speak;speak=function(t,o){__sp.push(String(t));return _s.apply(this,arguments)}");
      const msg = ch === 'Matthias' || /^(Luna|Hajime|James)$/.test(ch) ? `GTP, ${delta} behind.` : `GTP、${delta}秒後方。`;
      await h.bridge({ type: 'radio', trigger: 'multiclass', stage, class_name: 'GTP', delta, count: 1, gap_source: 'sdk_est_time', target_car_idx: 9, target_car_number: '9', shape: 'single', clusters: [1], prio: stage === 1 ? 4 : 1, approach_limit_s: lim, message: msg });
      await h.sleep(300);
      const sp = JSON.parse(h.ev('JSON.stringify(__sp)')).filter(t => /GTP/.test(t));
      ck(`${ch} stage${stage}：「${lim}秒以内」の二段階で話し、小数を読まない`, sp.length >= 1 && sp.every(t => w.test(t) && !/\d\.\d/.test(t)), sp);
      h.dom.window.close();
    }
  }
  console.log(`B317 reflex wording: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(2); });
