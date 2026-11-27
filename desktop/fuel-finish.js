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
      return jp ? `給油完了。予測どおりなら届くけど、チェッカーが1周増える可能性があって、その場合は約${um}L足りない。節約していこう。`
        : `Fuel done. On the forecast it reaches the finish, but one possible extra lap would leave us about ${um} L short. Save fuel.`;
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

  // 給油を確認した後の「もう一度ピット」の自発案内を抑止してよい条件（理由を返す。null＝抑止しない）。
  //   抑止しない：給油前／長耐久の複数回停止／**必須給油回数が未達**／節約で届かない(stop_needed。**チェッカーが1周増える側**でも同じ基準：R-B314-5)。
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
    if (r && r.upper && r.upper.ready && r.upper.verdict === 'stop_needed') return null;
    if (!r || !r.ready) return o.kind === 'undercut_proposal' ? 'refuelled_no_second_stop:unknown' : null;
    return 'refuelled_no_second_stop:' + v;
  }

  const api = { evaluate, lapsLeft, postStopSentence, repitSuppression, SAVE_MAX_RATIO };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.PitwallFuelFinish = api;
})(typeof window !== 'undefined' ? window : globalThis);
