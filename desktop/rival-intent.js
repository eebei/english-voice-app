(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.PitwallRivalIntent = api;
}(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  // 315 §24.19前半：同クラスの近い相手が「早めに入る／引っ張る」のどちらへ傾いて見えるかを、観測した位置とペースから毎周更新する。
  // 相手の燃料・燃費・意図は見えない。出すのは傾きと理由だけで、確率や停止周の断定はしない。作戦の数値比較は変えない。
  const D = Object.freeze({ nearEachSide: 2, heldGapS: 1.5, fasterByS: 0.3, clearGapS: 4.0, lapsToLean: 2 });

  const fin = v => typeof v === 'number' && Number.isFinite(v);

  function createState() { return { scope: '', lap: null, cars: new Map(), outcomes: [] }; }

  /** view = undercut-forecast の buildView の結果。自車の周が進むごとに1回だけ評価する。 */
  function update(state, view, scope, ownLap) {
    if (state.scope !== scope) Object.assign(state, createState(), { scope });
    if (!view || !view.own || view.own.state !== 'observed' || !fin(ownLap) || state.lap === ownLap) return { rivals: [], changes: [], outcomes: [] };
    state.lap = ownLap;
    const own = view.own;
    const field = view.cars.filter(c => c.cls === own.cls && c.state === 'observed' && fin(c.progress)).sort((a, b) => b.progress - a.progress);
    const near = field.filter(c => c.i !== own.i && Math.abs(c.progress - own.progress) <= 0.5);
    const ahead = near.filter(c => c.progress > own.progress).slice(-D.nearEachSide);
    const behind = near.filter(c => c.progress < own.progress).slice(0, D.nearEachSide);
    const outcomes = [];
    // 停止の実績は、近くにいなくなった車の分も拾う（ピット後は遠くへ戻る）。
    for (const c of view.cars) {
      const s = state.cars.get(c.i);
      if (s && (c.stops_done > s.stops || c.on_pit_now) && !s.stopRecorded) {
        s.stopRecorded = true;
        outcomes.push({ car_idx: c.i, no: c.no, predicted: s.leaning, reasons: s.reasons, seen_stop_own_lap: ownLap, leaning_since_lap: s.since,
          basis: c.stops_inferred > 0 && c.stops_inferred >= c.stops_done ? 'inferred' : 'observed' });
      }
    }
    state.outcomes.push(...outcomes);
    const rivals = [], changes = [];
    for (const [side, list] of [['ahead', ahead], ['behind', behind]]) {
      for (const c of list) {
        let s = state.cars.get(c.i);
        if (!s) { s = { held: 0, clear: 0, leaning: 'unknown', reasons: [], since: ownLap, stops: c.stops_done, aheadIdx: null, stopRecorded: false, lap: null }; state.cars.set(c.i, s); }
        if (c.stops_done > s.stops) s.stops = c.stops_done;
        const k = field.indexOf(c), front = k > 0 ? field[k - 1] : null;
        const gapS = front && c.pace ? (front.progress - c.progress) * c.pace.value : null;
        const held = gapS !== null && gapS <= D.heldGapS && front.pace && c.pace && c.pace.value <= front.pace.value - D.fasterByS;
        const clear = !front || (gapS !== null && gapS >= D.clearGapS);
        // 周が飛んだ（見えていなかった）時は、続いていたとは数えない。
        const continuous = s.lap === null || ownLap - s.lap === 1;
        s.held = held ? (continuous ? s.held + 1 : 1) : 0;
        s.clear = clear ? (continuous ? s.clear + 1 : 1) : 0;
        const previousAhead = s.aheadIdx === null ? null : view.cars.find(x => x.i === s.aheadIdx);
        const freed = !!(previousAhead && previousAhead.i !== (front && front.i) && (previousAhead.on_pit_now || previousAhead.stops_done > s.aheadStops));
        s.aheadIdx = front ? front.i : null;
        s.aheadStops = front ? front.stops_done : null;
        s.lap = ownLap;
        let leaning = 'unknown', reasons = [];
        if (c.stops_done >= 1 || c.on_pit_now) { leaning = 'stopped'; reasons = [c.stops_inferred > 0 && c.stops_inferred >= c.stops_done ? 'stop_inferred' : 'stop_observed']; }
        else if (s.held >= D.lapsToLean) { leaning = 'early'; reasons = ['held_behind_slower']; }
        else if (freed) { leaning = 'extend'; reasons = ['car_ahead_pitted']; }
        else if (s.clear >= D.lapsToLean) { leaning = 'extend'; reasons = ['clear_air']; }
        else if (s.leaning === 'extend' && s.reasons[0] === 'car_ahead_pitted' && clear) { leaning = 'extend'; reasons = s.reasons; }
        const changed = leaning !== s.leaning;
        if (changed) s.since = ownLap;
        s.leaning = leaning; s.reasons = reasons;
        const row = { car_idx: c.i, no: c.no, side, leaning, reasons, held_laps: s.held, clear_laps: s.clear };
        rivals.push(row);
        if (changed && (leaning === 'early' || (leaning === 'extend' && reasons[0] === 'car_ahead_pitted'))) changes.push(row);
      }
    }
    return { rivals, changes, outcomes };
  }

  const nameOf = (r, jp) => (jp ? (r.side === 'ahead' ? '前の' : '後ろの') + '#' + r.no : '#' + r.no + (r.side === 'ahead' ? ' ahead' : ' behind'));

  function sentence(r, lang) {
    const jp = lang === 'jp', who = nameOf(r, jp);
    if (r.leaning === 'stopped') {
      const inferred = r.reasons[0] === 'stop_inferred';
      return jp ? who + (inferred ? 'は一度入ったと推定している。' : 'はもうピットに入った。') : who + (inferred ? ' has probably stopped.' : ' has already stopped.');
    }
    if (r.leaning === 'early') return jp ? who + 'は前より速いのに詰まってる。早めに入る見方を強める。' : who + ' is quicker but held up. I lean towards an early stop.';
    if (r.leaning === 'extend') {
      const freed = r.reasons[0] === 'car_ahead_pitted';
      return jp ? who + (freed ? 'は前の車がピットに入って空いた。引っ張る見方を強める。' : 'は前が空いて走れている。急いで入る理由は見えない。')
        : who + (freed ? ' has clear air after the car ahead pitted. I lean towards them extending.' : ' is running in clear air. I see no reason for them to stop early.');
    }
    return jp ? who + 'の停止時期は、まだ手掛かりが無い。' : 'No clue yet on when ' + who + ' will stop.';
  }

  const QUESTION = /(?:(後ろ|後続|後方|うしろ)|(前の車|前方の車|前の相手|前のやつ|前(?=は(?:いつ|そろそろ|まだ)))|[#＃]?(\d{1,3})\s*番).{0,16}(?:いつ|そろそろ|もうすぐ|まだ).{0,10}(?:入|ピット)|when (?:will|is) (?:the car )?(?:(behind)|(ahead)|(?:number |#)(\d{1,3})).{0,16}(?:pit|stop)/i;

  function question(text) {
    const m = String(text || '').match(QUESTION);
    if (!m) return null;
    return { side: m[1] || m[4] ? 'behind' : m[2] || m[5] ? 'ahead' : null, no: m[3] || m[6] || null };
  }

  function answer(rivals, asked, lang) {
    const jp = lang === 'jp';
    // 前なら自車に最も近い車（配列は前→自車の順）、後ろなら先頭が最も近い。
    const list = (rivals || []).filter(r => r.side === asked.side);
    const target = asked.no !== null ? (rivals || []).find(r => String(r.no) === String(asked.no))
      : asked.side === 'ahead' ? list[list.length - 1] : list[0];
    if (!target) return jp ? 'その車の動きは今は見えていない。停止時期は言えない。' : 'I cannot see that car well enough to call their stop.';
    return sentence(target, lang) + (target.leaning === 'stopped' ? '' : jp ? '相手の燃料は見えないので確定ではない。' : ' Their fuel is not visible, so this is not certain.');
  }

  return { DEFAULTS: D, createState, update, sentence, question, answer };
}));
