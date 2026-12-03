#!/usr/bin/env node
'use strict';
// Build 315：Monza実走（12/3）の会話を実renderer経由で再生する。有料API・実音声は使わない。
const H = require('./tests-fullrenderer-harness.js');
let pass = 0, fail = 0;
const check = (label, ok, detail) => {
  (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + label + (ok || detail === undefined ? '' : '  -> ' + JSON.stringify(detail)));
  ok ? pass++ : fail++;
};

async function turn(prior, text) {
  const h = H.boot({ chat: () => ({ text: 'インシデント11、了解。ここからは接触を避けていこう。' }) });
  await h.sleep(300);
  h.enterRace({ track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020' });
  for (const line of prior) h.w.eval(`addMsg('ai',${JSON.stringify(line)})`);
  const before = h.diag(/DISPUTE_/).length;
  await h.say(text);
  await h.sleep(200);
  const out = { dispute: h.diag(/DISPUTE_/).slice(before), chats: h.state.chats.length,
    said: h.diag(/\[LunaJP\]/).join('\n') };
  h.dom.window.close();
  return out;
}

(async () => {
  // #25：インシデント数を述べていない直前発話しか無い所へ、Driverが数を報告した。
  for (const [label, text] of [
    ['実走の言い方', 'ちょっとインシデントが増えちゃったな。今 11 あるよ。インシデント 11。'],
    ['言い換え', 'インシデントもう9だよ'],
  ]) {
    const r = await turn(['接触が続いてる。冷静に。', '前6.2秒。'], text);
    check(`#25 ${label}：報告は訂正にせず、取り消すと言わない`,
      r.dispute.length === 0 && /インシデント11、了解/.test(r.said) && !/取り消す/.test(r.said), { dispute: r.dispute, said: r.said });
    check(`#25 ${label}：発話は会話の返答まで届く`, r.chats === 1, { chats: r.chats });
  }
  // 逆側：Lunaが数を述べた後の言い直しは、今まで通り訂正。
  const c = await turn(['インシデント9。'], 'インシデント11だよ。');
  check('述べた数への言い直しは訂正のまま', c.dispute.some(t => /DISPUTE_DETECTED/.test(t) && /incidents/.test(t)), c.dispute);
  // 逆側：否定を伴えば、Lunaが述べていない軸でも訂正のまま。
  const n = await turn(['前6.2秒。'], '違う、インシデントは11だよ');
  check('否定を伴う指摘は訂正のまま', n.dispute.some(t => /DISPUTE_DETECTED/.test(t)), n.dispute);

  // インシデント点の増加を接触と言い切らない／ベストはタイム→更新→改善量。実bridge messageから実画面の文を作る。
  const h = H.boot({});
  await h.sleep(300);
  h.enterRace({ track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020' });
  const lines = (data) => { const out = new Set(); for (let i = 0; i < 60; i++) out.add(h.w.eval(`oishiRadio(${JSON.stringify(data)},false)`)); return [...out]; };
  for (const [label, data] of [['連続', { delta: 2, recent: 3 }], ['大きい', { delta: 4, recent: 1 }], ['通常', { delta: 2, recent: 1 }]]) {
    const got = lines({ trigger: 'incident', ...data });
    check(`インシデント（${label}）は接触と言い切らない`, got.length > 0 && got.every(t => /インシデント/.test(t) && !/接触/.test(t)), got);
  }
  const best = lines({ trigger: 'personal_best', time: '1:48.086', diff: 0.35 });
  check('ベスト更新はタイム→更新→改善量の順', best.length === 1 && /^1:48\.086。ベスト更新。0\.35アップ。$/.test(best[0]), best);
  h.dom.window.close();

  // #10：予選中の「次の決勝は何分？」に、今のセッションの形式を返さない。
  const q = H.boot({ chat: () => ({ text: '了解。' }) });
  await q.sleep(300);
  q.enterRace({ track: 'Autodromo Nazionale Monza', car: 'Mercedes-AMG GT3 2020' });
  q.w.eval(`lastSessionType='Lone Qualify'; lastSessionNum=1; lastWeekendAuthority={session_details:{1:{session_type:'Lone Qualify'},2:{session_type:'Race',session_time:'2700.0000 sec',session_laps_text:'unlimited'}}}`);
  await q.say('次は 決勝 レース 何分のレース かわかる？ 何分のレースなのか？');
  await q.sleep(200);
  const quali = q.diag(/\[LunaJP\]/).join('\n');
  check('#10 予選中の次の決勝の質問は決勝の長さで答える', /決勝は45分/.test(quali) && !/今は周回レース/.test(quali), quali);
  q.dom.window.close();

  console.log(`\n=== b315 monza conversation: ${pass} passed, ${fail} failed ===`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
