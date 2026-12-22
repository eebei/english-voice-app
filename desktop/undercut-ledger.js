// 322（Owner採用 12/22）：アンダーカット提案の「取得値 → 比較 → 推奨 → 実績」を1本の記録でつなぐ。
//   ・提案した時点の根拠（ピット損失・燃料・相手・復帰交通）と、比べた案を記録する。
//   ・「なんでその判断？」「他の案は？」には、この記録から決定論で答える（数字を作らない。出所が仮定なら仮定と言う）。
//   ・条件が変わって推奨が変わった時は、何が変わったかを一言添えて代案を出す。
//   ・ピットを実行したら、予想と実際（給油量・入った周・相手の前後）を一度だけ照合する。
//   前後の秒差は、周内位置×ペースの換算が画面の秒差と一致するか未確認なので、実績の照合では前後だけを言う。
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.PitwallUndercutLedger = factory();
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';
  const fin = v => (v === null || v === undefined || v === '' || typeof v === 'boolean') ? null : (Number.isFinite(Number(v)) ? Number(v) : null);
  const r1 = v => (v === null ? null : Math.round(v * 10) / 10);
  const OPT_JA = { now: '今入る', next: '次の周に入る', limit: '限界まで待つ', normal: '基準どおり' };
  const OPT_EN = { now: 'pit now', next: 'pit next lap', limit: 'wait to the limit', normal: 'stick to the base plan' };
  const sourceJa = s => (s === 'observed' || s === 'measured' || s === 'calibrated') ? '実測' : s === 'driver_declared' ? '本人の申告' : s === 'assumed' ? '仮定' : s === 'synthetic' ? '合成' : '出所不明';
  const sourceEn = s => (s === 'observed' || s === 'measured' || s === 'calibrated') ? 'measured' : s === 'driver_declared' ? 'driver-declared' : s === 'assumed' ? 'assumed' : s === 'synthetic' ? 'synthetic' : 'unknown source';
  const inputOf = (sec, key) => (sec && Array.isArray(sec.inputs) ? sec.inputs.find(x => x.key === key) : null) || null;
  const gapWorst = o => { const g = (o.vs_rivals || []).map(v => fin(v.gap_s)).filter(v => v !== null); return g.length ? Math.max(...g) : null; };

  // 提案を出した計算（sec）と提案文（pr）から、後で説明・照合できる記録を作る。
  function makeRecord(sec, pr, nowMs) {
    if (!sec || !sec.decision || !sec.decision.recommendation) return null;
    const rec = sec.decision.recommendation, ref = pr && Array.isArray(pr.refs) && pr.refs[0] ? pr.refs[0] : null;
    const pick = key => { const x = inputOf(sec, key); return x ? { value: fin(x.value), source: x.source || null } : null; };
    return {
      id: sec.calc_id || null, race: sec.race ? sec.race.race_instance_id : null, session: sec.race ? sec.race.session_num : null,
      lap: sec.observed_at ? fin(sec.observed_at.lap) : null, at: fin(nowMs),
      option_id: rec.option_id, pit_lap: fin(rec.pit_lap), add_l: fin(rec.add_l), decide_by_lap: fin(rec.decide_by_lap),
      worst_case_gap_s: fin(rec.worst_case_gap_s), leads_in_all: rec.leads_in_all_assumptions === null || rec.leads_in_all_assumptions === undefined ? null : rec.leads_in_all_assumptions === true,
      stop_required_for_fuel: rec.stop_required_for_fuel !== false,
      rival: ref ? { no: ref.rival_no === undefined ? null : String(ref.rival_no), car_idx: Number.isInteger(ref.car_idx) ? ref.car_idx : null, stops_done: fin(ref.stops_done) } : null,
      inputs: { fuel_l: pick('own.fuel_l'), burn_l: pick('own.fuel_per_lap_l'), transit_s: pick('pit.transit_extra_s'), stall_s: pick('pit.fixed_stall_s'), rate_s_per_l: pick('pit.fuel_rate_s_per_l') },
      coverage: { clear: !!(sec.coverage && sec.coverage.clear_claim_allowed), observed: sec.coverage ? fin(sec.coverage.observed_now) : null, roster: sec.coverage ? fin(sec.coverage.roster_competitors) : null },
      options: (sec.options || []).filter(o => o && !o.excluded && !o.same_lap_as).map(o => ({ id: o.id, pit_lap: fin(o.pit_lap), add_l: fin(o.add_l), worst_gap_s: gapWorst(o) })),
      flips: ((sec.decision.flips_when) || []).slice(0, 2).map(f => ({ condition: f.condition, option_id: f.best_option_id, pit_lap: fin(f.best_pit_lap) })),
      status: 'proposed', actual: null, reconciled: null,
    };
  }

  // 前の提案から推奨が変わった時の理由（確かめられるものだけ）。なければ null。
  function changeReason(prev, cur) {
    if (!prev || !cur || prev.race !== cur.race || prev.session !== cur.session) return null;
    if (prev.option_id === cur.option_id && prev.pit_lap === cur.pit_lap) return null;
    if (prev.rival && (!cur.rival || prev.rival.no !== cur.rival.no)) return 'rival';
    if (prev.rival && cur.rival && cur.rival.stops_done !== null && prev.rival.stops_done !== null && cur.rival.stops_done > prev.rival.stops_done) return 'rival_stopped';
    if (prev.stop_required_for_fuel !== cur.stop_required_for_fuel) return 'fuel';
    if (prev.coverage.clear !== cur.coverage.clear) return 'coverage';
    if (prev.worst_case_gap_s !== null && cur.worst_case_gap_s !== null && Math.abs(prev.worst_case_gap_s - cur.worst_case_gap_s) >= 1) return 'gap';
    return 'recalc';
  }
  function changePrefix(reason, lang) {
    const ja = lang !== 'en';
    const m = ja ? { rival: '相手の想定が変わった', rival_stopped: '相手が先に入った', fuel: '燃料の見込みが変わった', coverage: '見える車が変わった', gap: '車間が変わった', recalc: '計算を更新した' }
      : { rival: 'The rival assumption changed', rival_stopped: 'The rival has pitted', fuel: 'The fuel outlook changed', coverage: 'The cars we can see changed', gap: 'The gaps changed', recalc: 'The calculation updated' };
    return ja ? `条件が変わった（${m[reason] || m.recalc}）。` : `Conditions changed: ${(m[reason] || m.recalc).toLowerCase()}. `;
  }

  function gapPhrase(g, ja) {
    if (g === null) return ja ? '差は出せない' : 'no gap available';
    const a = r1(Math.abs(g));
    if (ja) return g < 0 ? `約${a}秒前` : g > 0 ? `約${a}秒後ろ` : '同じ';
    return g < 0 ? `about ${a} s ahead` : g > 0 ? `about ${a} s behind` : 'level';
  }

  // 「なんでその判断？」「他の案は？」への決定論の返答。cur＝いまの記録（推奨が変わっていれば代案として言う）。
  //   opts.fuelSave：{available:true,save_per_lap_l} または {available:false}。無ければ燃費セーブには触れない。
  function basisReply(rec, cur, lang, opts) {
    if (!rec) return null;
    const ja = lang !== 'en', O = ja ? OPT_JA : OPT_EN, o = opts || {};
    const parts = [];
    const changed = cur && (cur.option_id !== rec.option_id || cur.pit_lap !== rec.pit_lap);
    if (changed) parts.push(ja ? `いまは「${O[cur.option_id] || cur.option_id}」（${cur.pit_lap}周目）案に変わっている。` : `It has changed: now ${O[cur.option_id] || cur.option_id} (lap ${cur.pit_lap}).`);
    const base = changed ? cur : rec, i = base.inputs || {};
    const src = x => x ? (ja ? sourceJa(x.source) : sourceEn(x.source)) : null;
    const used = [];
    if (i.fuel_l && i.burn_l && i.fuel_l.value !== null && i.burn_l.value !== null) used.push(ja ? `残燃料${r1(i.fuel_l.value)}L・1周${r1(i.burn_l.value)}L` : `fuel ${r1(i.fuel_l.value)} L at ${r1(i.burn_l.value)} L per lap`);
    if (i.transit_s && i.stall_s && i.transit_s.value !== null && i.stall_s.value !== null) used.push(ja ? `ピットの通過${r1(i.transit_s.value)}秒・作業${r1(i.stall_s.value)}秒（${src(i.transit_s)}）` : `pit transit ${r1(i.transit_s.value)} s and stop ${r1(i.stall_s.value)} s (${src(i.transit_s)})`);
    if (base.rival && base.rival.no) used.push(ja ? `#${base.rival.no}の動き（先に入る想定は仮定）` : `car ${base.rival.no}'s move (its stop timing is assumed)`);
    if (base.coverage && base.coverage.roster) used.push(ja ? (base.coverage.clear ? '復帰区間は全車を観測' : `復帰区間は${base.coverage.observed}／${base.coverage.roster}台しか見えていない`) : (base.coverage.clear ? 'rejoin zone fully observed' : `only ${base.coverage.observed} of ${base.coverage.roster} cars visible in the rejoin zone`));
    parts.push((ja ? `「${O[base.option_id] || base.option_id}」（${base.pit_lap}周目）案の根拠は、` : `Basis for ${O[base.option_id] || base.option_id} (lap ${base.pit_lap}): `) + (used.length ? used.join(ja ? '、' : '; ') : (ja ? '使った値を確認できない' : 'inputs not available')) + (ja ? '。' : '. '));
    const alts = (base.options || []).filter(x => x.worst_gap_s !== null);
    if (alts.length > 1) parts.push((ja ? '比べた案（最悪の相手に対する共通地点での前後）：' : 'Compared (worst-case rival at the common point): ') + alts.map(x => `${O[x.id] || x.id}${ja ? '＝' : ' = '}${gapPhrase(x.worst_gap_s, ja)}`).join(ja ? '、' : ', ') + (ja ? '。' : '. '));
    if (o.fuelSave && o.fuelSave.available === true && fin(o.fuelSave.save_per_lap_l) !== null) parts.push(ja ? `燃費セーブ案：1周約${r1(fin(o.fuelSave.save_per_lap_l))}L節約すれば、もう一度入らずに届く見込み。` : `Fuel saving: about ${r1(fin(o.fuelSave.save_per_lap_l))} L per lap would avoid another stop. `);
    else if (o.fuelSave && o.fuelSave.available === false) parts.push(ja ? '燃費セーブ案：節約だけでは足りず、停止は避けられない。' : 'Fuel saving: saving alone is not enough, a stop is still needed. ');
    else if (base.stop_required_for_fuel === false) parts.push(ja ? '燃料上は停止なしでも届く見込み。義務ピットの規則は未確認。' : 'Fuel alone could reach the finish without a stop; mandatory-stop rules are unconfirmed. ');
    if (base.flips && base.flips[0]) parts.push(ja ? `条件が変わると：${base.flips[0].condition}なら「${O[base.flips[0].option_id] || base.flips[0].option_id}」（${base.flips[0].pit_lap}周目）案。` : `It would change if: ${base.flips[0].condition} → ${O[base.flips[0].option_id] || base.flips[0].option_id} (lap ${base.flips[0].pit_lap}). `);
    return parts.join('').trim();
  }

  // ピット実行後の照合。actual：{pit_lap, add_l, rival_side:'ahead'|'behind'|null（相手から見た自車の前後。ahead＝自車が前）, rival_stopped:true|false|null}
  function reconcile(rec, actual, lang) {
    if (!rec || !actual) return null;
    const ja = lang !== 'en', O = ja ? OPT_JA : OPT_EN, lines = [];
    let verdict = 'not_comparable';
    const predictedLead = rec.worst_case_gap_s === null ? null : rec.worst_case_gap_s < 0;
    // 予想は「相手も入った後の共通地点」での前後。相手がまだ入っていない間は前後を判定しない。
    if (rec.rival && rec.rival.no && actual.rival_stopped === true && (actual.rival_side === 'ahead' || actual.rival_side === 'behind')) {
      const own = actual.rival_side === 'ahead';
      if (predictedLead === null) verdict = 'not_comparable';
      else verdict = predictedLead === own ? 'as_predicted' : own ? 'better' : 'worse';
      const said = actual.rival_stopped === true ? (ja ? `#${rec.rival.no}は入って` : `car ${rec.rival.no} pitted and`) : actual.rival_stopped === false ? (ja ? `#${rec.rival.no}は入らず` : `car ${rec.rival.no} stayed out and`) : (ja ? `#${rec.rival.no}は` : `car ${rec.rival.no} is`);
      const side = own ? (ja ? '自車が前' : 'we are ahead') : (ja ? '自車が後ろ' : 'we are behind');
      const exp = predictedLead === null ? '' : (ja ? `想定は${predictedLead ? '自車が前' : '自車が後ろ'}。` : `We expected ${predictedLead ? 'to be ahead' : 'to be behind'}. `);
      lines.push(ja ? `${said}、いまは${side}。${exp}` : `${said} ${side} now. ${exp}`);
    }
    if (fin(actual.add_l) !== null && rec.add_l !== null) lines.push(ja ? `給油は予定${r1(rec.add_l)}Lに対して実際${r1(fin(actual.add_l))}L。` : `Fuel added ${r1(fin(actual.add_l))} L against ${r1(rec.add_l)} L planned. `);
    if (fin(actual.pit_lap) !== null && rec.pit_lap !== null) lines.push(fin(actual.pit_lap) === rec.pit_lap ? (ja ? `入ったのは予定の${rec.pit_lap}周目どおり。` : `Pitted on the planned lap ${rec.pit_lap}. `) : (ja ? `入ったのは${fin(actual.pit_lap)}周目（予定は${rec.pit_lap}周目）。` : `Pitted on lap ${fin(actual.pit_lap)} (planned ${rec.pit_lap}). `));
    if (!lines.length) return null;
    const head = ja ? `答え合わせ（${O[rec.option_id] || rec.option_id}案）。` : `Check on the call (${O[rec.option_id] || rec.option_id}). `;
    return { verdict, text: (head + lines.join('')).trim() };
  }

  // 質問が「いまの提案の根拠／他の案との比較」を聞いているか。
  const BASIS_RE = /根拠|理由|なんで|なぜ|何で|どうして|何を見て|どのデータ|どこを見て|\bwhy\b|basis|reason|what did you (?:use|base)/i;
  // 他案の比較：案・提案を指す語か、「待つとどうなる」だけ。燃費・タイヤ・ピット作業一般の質問は拾わない。
  const COMPARE_RE = /他の案|別の案|ほかの案|代案|セーブ案|節約案|待つ(?:と|なら|場合)(?:どう|どれ|何秒)|待ったら(?:どう|どれ)|other option|alternative|what if we wait|compare (?:the )?(?:options|plans)/i;
  // 根拠の質問は「いまの提案・判断・入る周」を指す語がある時だけ（「ピットリミッターはなんで必要？」「さっきのピット作業はなんで遅かった？」は別の質問）。
  const PIT_CONTEXT_RE = /その案|提案|(?:その|いまの|さっきの|今の)判断|その(?:コール|指示)|アンダーカット|オーバーカット|入る(?:の|べき|理由|根拠|周)|今入る|次(?:の周)?に入る|\bwhy (?:are we |do we |should we |pit|box)|that (?:call|plan|decision)|your (?:call|plan|decision)|the (?:call|plan|undercut)|undercut|overcut/i;
  const BARE_BASIS_RE = /^(?:その)?(?:根拠|理由)(?:は|って|を教えて)?[？?]?$/;
  function isBasisQuestion(text) {
    const s = String(text || '').trim();
    if (!s) return false;
    if (/ピットロス|給油量|何周|何L|いくら/.test(s) && !BASIS_RE.test(s)) return false;
    if (COMPARE_RE.test(s)) return true;
    return BASIS_RE.test(s) && (PIT_CONTEXT_RE.test(s) || BARE_BASIS_RE.test(s));
  }
  // 燃費セーブ案の目安：完走までの周回(高い側)×燃費に対し、残燃料＋予備でどれだけ足りないか。1周あたりの節約が燃費の10%以内なら「届く見込み」、超えれば「節約だけでは足りない」。
  //   見積りが取れない時は null（燃費セーブには触れない）。
  function fuelSaveNeed(sec) {
    if (!sec || !sec.own || !sec.finish_lap_range) return null;
    const fuel = fin(sec.own.fuel_l), lap = fin(sec.own.lap), hi = fin(sec.finish_lap_range.high);
    const bi = inputOf(sec, 'own.fuel_per_lap_l'), ri = inputOf(sec, 'own.reserve_l');
    const burn = bi ? fin(bi.value) : null, reserve = ri ? (fin(ri.value) || 0) : 0;
    if (fuel === null || lap === null || hi === null || burn === null || !(burn > 0)) return null;
    const laps = Math.max(1, hi - lap + 1), need = laps * burn + reserve - fuel;
    if (need <= 0) return { available: true, save_per_lap_l: 0, already_enough: true };
    const per = need / laps;
    return per <= burn * 0.1 ? { available: true, save_per_lap_l: Math.round(per * 100) / 100 } : { available: false, save_per_lap_l: Math.round(per * 100) / 100 };
  }
  return { fuelSaveNeed, makeRecord, changeReason, changePrefix, basisReply, reconcile, isBasisQuestion, OPT_JA };
}));
