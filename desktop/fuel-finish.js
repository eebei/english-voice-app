'use strict';
// B314 #1・#2：本人がチェッカーを受けるまでの燃料判定（1か所の正本）。
//   必要量＝1周の消費 ×（S/F通過の残り回数 − いまの周で走り終えた割合）。周の途中で丸ごと1周分を数えない。
//     11/25 Sebring：20:43:18 残14.9L・残り通過4・周内0.26 → 必要約14.1L・余り約0.8L（実際の本人finish残量0.68L）。
//     旧計算は 必要15.2L＝「0.3L足りない」、24秒後に「1.1L足りない」と悪化して見えた。
//   判定：enough（余りが1周分以上）／marginal（余りはあるが1周分未満：チェッカーが1周増えると足りない）／
//     save（不足だが節約で届く範囲）／stop_needed（節約では届かない）／unknown（値が揃わない）。
//   SAVE_MAX_RATIO は節約で届くとみなす1周あたりの上限（消費の7%）。**暫定値**：車種・コースでの実証は未了。
(function (root) {
  const SAVE_MAX_RATIO = 0.07;
  const num = (v) => (v === null || v === undefined || v === '' || !Number.isFinite(Number(v))) ? null : Number(v);

  function lapsLeft(crossings, lapDistPct) {
    const c = num(crossings);
    if (c === null || c < 1) return null;
    const p = num(lapDistPct);
    const done = (p === null || p < 0 || p > 1) ? 0 : p;   // 周内位置が無ければ引かない（多めに見る）
    return Math.max(0, c - done);
  }

  function evaluate(input) {
    const i = input || {};
    const fuel = num(i.fuel_l), burn = num(i.burn_l), left = lapsLeft(i.crossings, i.lap_dist_pct);
    if (fuel === null || burn === null || !(burn > 0) || left === null || !(left > 0)) return { ready: false, verdict: 'unknown' };
    const need = burn * left, margin = fuel - need;
    let verdict, save = null;
    if (margin >= burn) verdict = 'enough';
    else if (margin >= 0) verdict = 'marginal';
    else { save = -margin / left; verdict = save <= burn * SAVE_MAX_RATIO ? 'save' : 'stop_needed'; }
    const res = { ready: true, verdict, need_l: need, margin_l: margin, laps_left: left, burn_l: burn, fuel_l: fuel, save_per_lap_l: save };
    // チェッカーまでの通過回数が1回増える可能性（Bridgeの上側予測）。判定(verdict)は予測値のまま、上側の結果を併せて返す。
    const c = num(i.crossings), u = num(i.crossings_upper);
    if (c !== null && u !== null && u > c) res.upper = evaluate({ fuel_l: fuel, burn_l: burn, crossings: u, lap_dist_pct: i.lap_dist_pct });
    return res;
  }

  // 給油完了後の一言（短い・次の行動つき）。conflictText は「設定の給油回数を済ませた」場合の前置き。
  function postStopSentence(res, lang, conflict) {
    if (!res || !res.ready) return null;
    const jp = lang !== 'en', m = Math.abs(res.margin_l).toFixed(1);
    // 1周増える可能性がある時は、「足りる」と言い切らず、増えた場合の余裕／不足を伝える。
    const U = res.upper;
    if (U && U.ready && (res.verdict === 'enough' || res.verdict === 'marginal') && U.verdict !== 'enough') {
      const um = Math.abs(U.margin_l).toFixed(1);
      if (U.margin_l >= 0) return jp ? `給油完了。ゴールまで届く見込み。ただチェッカーが1周増える可能性があって、その場合の余裕は約${um}Lしかない。少し節約していこう。`
        : `Fuel done. It should reach the finish, but there may be one extra lap, leaving only about ${um} L. Save a little.`;
      if (U.verdict === 'stop_needed') return jp ? `給油完了。予測どおりなら届くけど、チェッカーが1周増える可能性があって、その場合は約${um}L足りず、節約だけでは届かないかもしれない。もう一度入る可能性も残しておこう。`
        : `Fuel done. On the forecast it reaches the finish, but one possible extra lap would leave us about ${um} L short, maybe more than saving covers. Another stop is still possible.`;
      return jp ? `給油完了。予測どおりなら届くけど、チェッカーが1周増える可能性があって、その場合は約${um}L足りない。節約していこう。`
        : `Fuel done. On the forecast it reaches the finish, but one possible extra lap would leave us about ${um} L short. Save fuel.`;
    }
    // R-B315-5：中心の予測が「節約で届く」でも、1周増えた場合の不足を落とさない。節約で届かないなら言い切らない。
    if (U && U.ready && res.verdict === 'save' && U.margin_l < 0) {
      const um = Math.abs(U.margin_l).toFixed(1), s = res.save_per_lap_l.toFixed(2);
      if (U.verdict === 'stop_needed') return jp ? `給油完了。予測どおりなら約${m}L足りず、1周約${s}Lの節約で届く。ただチェッカーが1周増えると約${um}L足りず、節約だけでは届かないかもしれない。もう一度入る可能性も残しておこう。`
        : `Fuel done. On the forecast we are about ${m} L short and saving about ${s} L per lap covers it. One extra lap would leave us about ${um} L short, maybe more than saving covers. Another stop is still possible.`;
      const us = U.save_per_lap_l.toFixed(2);
      return jp ? `給油完了。約${m}L足りないけど、1周約${s}Lの節約で届く見込み。チェッカーが1周増えると約${um}L足りないから、その場合は1周約${us}Lの節約が要る。`
        : `Fuel done. About ${m} L short; saving about ${s} L per lap covers it. With one extra lap we would be about ${um} L short and need about ${us} L per lap.`;
    }
    if (res.verdict === 'enough') return jp ? `給油完了、このままゴールまで足りる（余裕約${m}L）。` : `Fuel done, enough to the finish (about ${m} L spare).`;
    if (res.verdict === 'marginal') return jp ? `給油完了。ゴールまで届く見込みだけど、余裕は約${m}Lでぎりぎり。チェッカーが1周増えると足りないから、少し節約していこう。`
      : `Fuel done. It reaches the finish, but only about ${m} L spare; one extra lap would leave us short, so save a little.`;
    if (res.verdict === 'save') { const s = res.save_per_lap_l.toFixed(2);
      return jp ? `給油完了。約${m}L足りないけど、1周あたり約${s}Lの節約で届く。もう一度入らず節約でいこう。`
        : `Fuel done. About ${m} L short; saving about ${s} L per lap covers it. Save instead of stopping again.`; }
    if (jp) return conflict ? `設定の給油${conflict}回は済んだが、約${m}L足りない、もう一度入る必要がある。` : `給油後でも約${m}L足りない、もう一度入る必要がある。`;
    return `${conflict ? `The set ${conflict} refuel(s) are done but we` : 'Even after the stop we'} are about ${m} L short, another stop is needed.`;
  }

  // 321（Owner 2026-12-20）：耐久の給油直後。チェッカーまでの総不足と「今のスティント」を分ける。
  //   今の残燃料で STINT_MIN_LAPS 周以上走れて、不足が一回の小さな追加では埋まらない（複数停止、または容量の SPLASH 割合を超える）時は、
  //   「もう一度入る必要がある」とは言わず、走れる周回と次の給油の見込みを返す。完走に追加給油が要る事実は落とさない。
  //   該当しなければ null（従来の案内）。
  const STINT_MIN_LAPS = 3, STINT_RESERVE_L = 0.5, SPLASH_FRACTION = 0.35;
  function stintAfterStop(res, opts) {
    const o = opts || {};
    if (!res || !res.ready || res.verdict !== 'stop_needed') return null;
    // 設定の給油回数を済ませた後の不足は、複数停止でなければ従来どおり不足量と設定との食い違いを言う。
    if (o.conflict === true && o.multi_stop !== true) return null;
    const cap = num(o.capacity_l), short = -res.margin_l;
    if (!(o.multi_stop === true || (cap !== null && cap > 0 && short > cap * SPLASH_FRACTION))) return null;
    const laps = Math.floor(Math.max(0, res.fuel_l - STINT_RESERVE_L) / res.burn_l + 1e-9);
    if (laps < STINT_MIN_LAPS) return null;   // 直近の不足は従来どおり警告する
    return { range_laps: laps, multi_stop: o.multi_stop === true };
  }
  // window：PitwallFuelWindow.forecast の結果（容量が無ければ null）。周が確定できないことは言わない。
  function stintSentence(stint, window_, lang, conflict) {
    if (!stint) return null;
    const jp = lang !== 'en', f = window_ || {}, n = stint.range_laps;
    const need = conflict ? (jp ? `設定の給油${conflict}回は済んだが、完走にはまだ給油が要る。` : `The set ${conflict} refuel(s) are done, but the finish still needs more fuel. `)
      : stint.multi_stop ? (jp ? '完走にはまだ給油が要る。' : 'We still need more fuel to finish. ')
        : (jp ? '完走にはもう一度給油が要る。' : 'We need one more refuel to finish. ');
    const head = need + (jp ? `この燃費なら残り約${n}周。` : `At this burn we have about ${n} laps of fuel. `);
    if (f.state === 'open') return head + (jp ? 'フューエルウインドーオープン。' : 'The fuel window is open.');
    if (f.state === 'waiting' && f.open_lap !== null) return head + (jp ? `次のフューエルウインドーは${f.open_lap}周目の見込み。` : `Next fuel window expected on lap ${f.open_lap}.`);
    if (f.state === 'unreachable' && f.last_feasible_lap !== null) return head + (jp ? `次のフューエルウインドーまでは届かない。次の給油は遅くとも${f.last_feasible_lap}周目の見込み。` : `That does not reach the next fuel window; expect the next stop by lap ${f.last_feasible_lap}.`);
    return head.trim();
  }

  // 給油を確認した後の「もう一度ピット」の自発案内を抑止してよい条件（理由を返す。null＝抑止しない）。
  //   抑止しない：給油前／長耐久の複数回停止／**必須給油回数が未達**／中心予測で節約しても届かない(stop_needed)。
  //   停止が要るかは中心予測で決める（監督 2026-11-27）。チェッカーが1周増える側だけの不足は停止の案内にせず、
  //   給油後の一言と節約の進捗(saveProgress)で注意として伝える。
  //   値が揃わない(unknown)時：追越し利益のための能動提案（undercut_proposal）は裏付けが無いので抑止する。
  //   Planの案内は、判断できないので抑止しない（R-B314-2）。基準案とBridgeの自動確定decisionが対象（R-B314-4）。箱コールはここを通さない。
  function repitSuppression(opts) {
    const o = opts || {};
    if (!(Number(o.refuels_done) >= 1)) return null;
    if (o.multi_stop === true) return null;
    const required = num(o.refuels_required);
    if (required !== null && Number(o.refuels_done) < required) return null;
    const r = o.result, v = r && r.verdict;
    if (v === 'stop_needed') return null;
    if (!r || !r.ready) return o.kind === 'undercut_proposal' ? 'refuelled_no_second_stop:unknown' : null;
    return 'refuelled_no_second_stop:' + v;
  }

  // 給油後、停止を出さずに保留している不足の目標と進み具合（監督 2026-11-27）。
  //   save：中心予測で節約が要る／upper_save・upper_over：予測どおりなら届くが1周増えると足りない／clear：不足なし。
  //   stop_needed は停止の案内（Plan）が受け持つので null。
  function saveProgress(res) {
    if (!res || !res.ready || res.verdict === 'stop_needed') return null;
    const U = res.upper;
    if (res.verdict === 'save') {
      const out = { kind: 'save', short_l: -res.margin_l, target_l: res.burn_l - res.save_per_lap_l };
      if (U && U.ready && U.verdict === 'stop_needed') out.upper_over_l = -U.margin_l;   // 1周増えると節約で届かない
      return out;
    }
    if (U && U.ready && U.margin_l < 0) return { kind: U.verdict === 'save' ? 'upper_save' : 'upper_over', short_l: -U.margin_l, target_l: res.burn_l + U.margin_l / U.laps_left };
    return { kind: 'clear', short_l: null, target_l: null };
  }
  // 状況が変わった時（種類の変化・目標が0.05L/周以上動いた）か、同じ不足が3周続いた時だけ言う。
  function saveProgressDue(prev, now, lap) {
    if (!now) return false;
    if (!prev) return now.kind !== 'clear';
    if (now.kind !== prev.kind) return true;
    return now.kind !== 'clear' && (lap - prev.lap >= 3 || Math.abs(now.target_l - prev.target_l) >= 0.05);
  }
  function saveProgressSentence(now, lastLapUsedL, lang) {
    if (!now) return null;
    const jp = lang !== 'en', u = num(lastLapUsedL);
    if (now.kind === 'clear') return jp ? '節約の分は足りた。このまま完走できる見込み。' : 'The saving is done. We should reach the finish from here.';
    const m = now.short_l.toFixed(1), t = now.target_l.toFixed(2);
    const last = u === null || !(u > 0) ? '' : jp ? `前の周は${u.toFixed(2)}L。` : ` Last lap used ${u.toFixed(2)} L.`;
    if (now.kind === 'save' && now.upper_over_l > 0) { const o = now.upper_over_l.toFixed(1);
      return (jp ? `予測どおりならゴールまで約${m}L不足で、1周${t}L以内なら届く。ただ1周増えると約${o}L足りず、節約だけでは届かないかもしれない。`
        : `On the forecast we are about ${m} L short; ${t} L per lap covers it. One extra lap would be about ${o} L short, maybe more than saving covers.`) + last; }
    if (now.kind === 'save') return (jp ? `ゴールまで約${m}L足りない。1周${t}L以内で走れば届く。` : `About ${m} L short to the finish. Keep each lap within ${t} L.`) + last;
    if (now.kind === 'upper_save') return (jp ? `予測どおりなら届く。1周増えると約${m}L足りないから、1周${t}L以内が安全。` : `On the forecast we make it. One extra lap would be about ${m} L short, so ${t} L per lap is safe.`) + last;
    // 入庫の案内は約束しない（追加の周が終盤で決まると、入れる時点を過ぎることがある）。
    return (jp ? `予測どおりなら届く。ただ1周増えると約${m}L足りず、節約だけでは届かないかもしれない。` : `On the forecast we make it, but one extra lap would be about ${m} L short, maybe more than saving covers.`) + last;
  }

  const api = { evaluate, lapsLeft, postStopSentence, repitSuppression, stintAfterStop, stintSentence, saveProgress, saveProgressDue, saveProgressSentence, SAVE_MAX_RATIO };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.PitwallFuelFinish = api;
})(typeof window !== 'undefined' ? window : globalThis);
