'use strict';
// B314 Owner Tool Use GO（2026-11-29）：LUNAが呼べる読取り／計算ツールと、設定「案」の作成。
//   事実は server が検証した raceContext と、同じレース・sessionに結んだ受信データだけから取る。LLMが渡すのは仮定だけ。
//   計算は燃料の共通契約（desktop/fuel-finish.js）を呼ぶ。別の計算式を作らない。
//   ここはLLM事業者に依存しない（定義＝name/description/input_schema、実行＝execute）。操作は一切しない。
const fuelFinish = require('./desktop/fuel-finish.js');
const { needsTool } = require('./desktop/tool-evidence.js');   // Desktopと同じ判定（端末内の回答へ渡すか、会話＋ツールへ送るか）

const SCHEMA_VERSION = 'pitwall-tools-1';
const LIMITS = Object.freeze({ maxRounds: 2, maxCallsPerRound: 3, timeoutMs: 12000, maxRivalCars: 24, maxLapSamples: 5, freshLapS: 300 });

const finite = v => typeof v === 'number' && Number.isFinite(v);
const within = (v, lo, hi) => finite(v) && v >= lo && v <= hi;
const int = v => Number.isInteger(v);
const round = (v, d = 2) => finite(v) ? Math.round(v * 10 ** d) / 10 ** d : null;
const object = v => !!v && typeof v === 'object' && !Array.isArray(v);

const DEFINITIONS = Object.freeze([
  {
    name: 'finish_fuel_scenario',
    description: 'ドライバー本人がチェッカーを受けるまでの燃料を、現在の正本の残り周回と実測値で計算する。燃費・給油量・残したい量を仮定して比較できる。仮定を指定しなければ現在の実測値を使う。結果は推定で、ピットの所要時間や入庫の時期は含まない。',
    input_schema: { type: 'object', additionalProperties: false, properties: {
      burn_l_per_lap: { type: 'number', minimum: 0.2, maximum: 30, description: '仮定する1周の燃費(L)。省略時は実測の参考値' },
      add_fuel_l: { type: 'number', minimum: 0, maximum: 300, description: '仮定する給油の追加量(L)。省略時は0' },
      reserve_l: { type: 'number', minimum: 0, maximum: 20, description: 'ゴール時に残したい量(L)。省略時は現在の予備の設定' },
    } },
  },
  {
    name: 'rival_pace',
    description: '同じクラスの車1台を特定して、観測した直近のラップと自分のラップを比べる。car_number・class_position・relation（ahead=すぐ前、behind=すぐ後ろ）のどれか1つで指定する。タイヤ交換・給油・ピット予定は分からない。',
    input_schema: { type: 'object', additionalProperties: false, properties: {
      car_number: { type: 'string', maxLength: 6 },
      class_position: { type: 'integer', minimum: 1, maximum: 128 },
      relation: { type: 'string', enum: ['ahead', 'behind'] },
    } },
  },
  {
    name: 'prepare_pit_fuel_setting',
    description: 'ピットの給油設定の「案」を作る。何も設定しない（シムへ送る操作の経路は未接続）。add_fuel_l を省略すると、現在の正本の計算の追加量を使う。',
    input_schema: { type: 'object', additionalProperties: false, properties: {
      add_fuel_l: { type: 'number', minimum: 0, maximum: 300 },
    } },
  },
]);

function cleanRivals(raw, race) {
  if (!object(raw) || !race || raw.race_instance_id !== race.race_instance_id || raw.session_num !== race.session_num) return null;
  const laps = list => (Array.isArray(list) ? list : []).filter(s => object(s) && within(s.lap_time_s, 20, 900) && within(s.age_s, 0, 3600))
    .slice(-LIMITS.maxLapSamples).map(s => ({ lap: int(s.lap) ? s.lap : null, lap_time_s: round(s.lap_time_s, 3), age_s: round(s.age_s, 0) }));
  const cars = (Array.isArray(raw.cars) ? raw.cars : []).slice(0, LIMITS.maxRivalCars).filter(c => object(c) && int(c.car_idx) && c.car_idx >= 0 && c.car_idx < 128 && int(c.class_pos) && c.class_pos >= 1 && c.class_pos <= 128)
    .map(c => ({ car_idx: c.car_idx, car_number: /^[0-9A-Za-z]{1,6}$/.test(String(c.car_number ?? '')) ? String(c.car_number) : null, class_pos: c.class_pos,
      gap_s: within(c.gap_s, -3600, 3600) ? round(c.gap_s, 2) : null, seen_age_s: within(c.seen_age_s, 0, 3600) ? round(c.seen_age_s, 0) : null, laps: laps(c.laps) }));
  return { cars, self_class_pos: int(raw.self_class_pos) && raw.self_class_pos >= 1 ? raw.self_class_pos : null, self_laps: laps(raw.self_laps) };
}

// raceContext は呼び出し側（server.js）で検証済みのもの。無効なら null を渡す。
function buildContext({ raceContext, toolData, now = Date.now(), deadlineMs = 30000 }) {
  const rc = object(raceContext) ? raceContext : null;
  const race = rc && rc.race_identity ? { race_instance_id: rc.race_identity.race_instance_id, session_num: rc.race_identity.session_num, driver_id: rc.race_identity.driver_id ?? null } : null;
  if (!rc || !race || !rc.freshness?.available || !rc.current_facts?.available) return { available: false, reason: !rc ? 'race_context_unavailable' : 'facts_unavailable' };
  const ref = rc.calculation_references?.fuel_strategy;
  const refValue = ref && ref.source_valid && finite(ref.age_s) && ref.age_s >= 0 && ref.age_s <= 300 && object(ref.value) ? ref.value : null;
  const ef = rc.effective_format;
  const data = object(toolData) && toolData.race_instance_id === race.race_instance_id && toolData.session_num === race.session_num ? toolData : null;
  const capacity = data && within(data.effective_fuel_capacity_l, 10, 300) ? data.effective_fuel_capacity_l
    : (refValue && within(refValue.effective_capacity_l, 1, 300) ? refValue.effective_capacity_l : null);
  return {
    available: true, race,
    snapshot: { canonical_snapshot_id: rc.freshness.canonical_snapshot_id, session_time_s: rc.freshness.session_time_s },
    observed_at_ms: rc.generated_at, valid_until_ms: rc.generated_at + deadlineMs, built_at_ms: now,
    facts: { fuel_l: rc.current_facts.fuel_level_l, current_lap: rc.current_facts.current_lap, lap_dist_pct: rc.current_facts.lap_dist_pct ?? null },
    finish: ef ? (ef.ready ? { crossings: ef.crossings, source: 'driver_corrected_format', upper: null } : { crossings: null, source: 'driver_corrected_format_incomplete', upper: null })
      : rc.current_facts.finish?.available ? { crossings: rc.current_facts.finish.remaining_sf_crossings, source: 'canonical_finish', upper: refValue && int(refValue.crossings_upper) ? refValue.crossings_upper : null }
        : refValue && int(refValue.estimated_crossings_to_finish) ? { crossings: refValue.estimated_crossings_to_finish, source: 'bridge_reference_estimate', upper: int(refValue.crossings_upper) ? refValue.crossings_upper : null }
          : { crossings: null, source: 'unavailable', upper: null },
    reference: ef || !refValue ? null : { avg_fuel_per_lap_l: within(refValue.strict_clean_avg_fuel_per_lap, 0.2, 30) ? refValue.strict_clean_avg_fuel_per_lap : (within(refValue.avg_fuel_per_lap, 0.2, 30) ? refValue.avg_fuel_per_lap : null),
      reserve_l: within(refValue.reserve_l, 0, 20) ? refValue.reserve_l : null, add_fuel_l: within(refValue.add_fuel_l, 0, 300) ? refValue.add_fuel_l : null, age_s: ref.age_s },
    capacity_l: capacity,
    // 走行中の指示に載る観測値（返答がそのまま述べてよい数値）。
    observed_aux: rc.auxiliary_observations ? { gap_ahead_s: rc.auxiliary_observations.gap_ahead, gap_behind_s: rc.auxiliary_observations.gap_behind,
      class_position: rc.auxiliary_observations.class_position, overall_class_position: rc.auxiliary_observations.position } : null,
    rivals: cleanRivals(data && data.rivals, race),
  };
}

function envelope(ctx, tool) {
  return { schema_version: SCHEMA_VERSION, tool, race_instance_id: ctx.race.race_instance_id, session_num: ctx.race.session_num, driver_id: ctx.race.driver_id,
    snapshot_id: ctx.snapshot.canonical_snapshot_id, session_time_s: ctx.snapshot.session_time_s, observed_at_ms: ctx.observed_at_ms, valid_until_ms: ctx.valid_until_ms };
}
const error = (code, extra) => ({ ok: false, error: code, ...(extra || {}) });

function checkInput(def, input) {
  if (!object(input)) return 'input_not_object';
  const props = def.input_schema.properties;
  for (const [k, v] of Object.entries(input)) {
    const p = props[k];
    if (!p) return 'unknown_field:' + k;
    if (p.type === 'number' && !(finite(v) && v >= p.minimum && v <= p.maximum)) return 'out_of_range:' + k;
    if (p.type === 'integer' && !(int(v) && v >= p.minimum && v <= p.maximum)) return 'out_of_range:' + k;
    if (p.type === 'string' && !(typeof v === 'string' && v.length <= (p.maxLength || 32) && (!p.enum || p.enum.includes(v)))) return 'invalid:' + k;
  }
  return null;
}

function finishScenario(ctx, input) {
  const burn = input.burn_l_per_lap ?? ctx.reference?.avg_fuel_per_lap_l ?? null;
  const missing = [];
  if (!finite(ctx.facts.fuel_l)) missing.push('current_fuel');
  if (burn === null) missing.push('fuel_per_lap');
  if (!int(ctx.finish.crossings) || ctx.finish.crossings < 1) missing.push('laps_to_finish');
  if (missing.length) return error('missing_data', { missing });
  const add = input.add_fuel_l ?? 0;
  const reserve = input.reserve_l ?? ctx.reference?.reserve_l ?? null;
  const r = fuelFinish.evaluate({ fuel_l: ctx.facts.fuel_l + add, burn_l: burn, crossings: ctx.finish.crossings, crossings_upper: ctx.finish.upper, lap_dist_pct: ctx.facts.lap_dist_pct });
  if (!r.ready) return error('not_computable');
  const part = x => ({ fuel_at_finish_l: round(x.margin_l), after_reserve_l: reserve === null ? null : round(x.margin_l - reserve),
    shortage_l: x.margin_l < 0 ? round(-x.margin_l) : 0, save_per_lap_l: round(x.save_per_lap_l), verdict: x.verdict, laps_left: round(x.laps_left),
    shortage_laps: x.margin_l < 0 ? round(-x.margin_l / burn) : 0 });
  const total = ctx.facts.fuel_l + add;
  return { ok: true, ...envelope(ctx, 'finish_fuel_scenario'),
    observed: { fuel_l: round(ctx.facts.fuel_l), current_lap: ctx.facts.current_lap, lap_dist_pct: round(ctx.facts.lap_dist_pct, 3), crossings_to_finish: ctx.finish.crossings, crossings_source: ctx.finish.source, crossings_upper: ctx.finish.upper, session_capacity_l: round(ctx.capacity_l) },
    assumptions: { burn_l_per_lap: round(burn, 3), burn_source: input.burn_l_per_lap === undefined ? 'measured_reference' : 'assumed', add_fuel_l: add, reserve_l: reserve, reserve_source: input.reserve_l === undefined ? 'current_setting' : 'assumed' },
    result: { ...part(r), if_one_more_lap: r.upper && r.upper.ready ? part(r.upper) : null },
    capacity: ctx.capacity_l === null ? { status: 'unverified', note: 'この session の許可容量が未取得' }
      : add > ctx.capacity_l || total > ctx.capacity_l + 1e-9 ? { status: 'exceeds_if_added_now', limit_l: round(ctx.capacity_l), note: '入庫までに消費して空く分は未計算' } : { status: 'fits', limit_l: round(ctx.capacity_l) },
    not_modelled: ['pit_loss_time', 'pit_timing', 'consumption_change'] };
}

function rivalPace(ctx, input) {
  const keys = ['car_number', 'class_position', 'relation'].filter(k => input[k] !== undefined);
  if (keys.length !== 1) return error('specify_exactly_one_target');
  const R = ctx.rivals;
  if (!R || !R.cars.length) return error('missing_data', { missing: ['rival_observations'] });
  let matches;
  if (input.car_number !== undefined) matches = R.cars.filter(c => c.car_number === String(input.car_number).replace(/^#/, ''));
  else if (input.class_position !== undefined) matches = R.cars.filter(c => c.class_pos === input.class_position);
  else {
    if (R.self_class_pos === null) return error('missing_data', { missing: ['own_class_position'] });
    const want = R.self_class_pos + (input.relation === 'ahead' ? -1 : 1);
    matches = R.cars.filter(c => c.class_pos === want);
  }
  if (!matches.length) return error('target_not_observed');
  if (matches.length > 1) return error('target_ambiguous', { candidates: matches.map(c => ({ car_number: c.car_number, class_position: c.class_pos })) });
  const car = matches[0];
  const fresh = list => list.filter(s => s.age_s <= LIMITS.freshLapS);
  const median = list => { const a = list.map(s => s.lap_time_s).sort((x, y) => x - y); if (!a.length) return null; const m = Math.floor(a.length / 2); return a.length % 2 ? a[m] : (a[m - 1] + a[m]) / 2; };
  const theirs = fresh(car.laps), ours = fresh(R.self_laps);
  const comparable = theirs.length >= 2 && ours.length >= 2;
  const delta = comparable ? round(median(ours) - median(theirs), 3) : null;
  return { ok: true, ...envelope(ctx, 'rival_pace'),
    target: { car_idx: car.car_idx, car_number: car.car_number, class_position: car.class_pos, gap_s: car.gap_s, seen_age_s: car.seen_age_s },
    observed: { rival_recent_laps: theirs, rival_lap_count: theirs.length, rival_median_s: round(median(theirs), 3), own_recent_clean_laps: ours, own_lap_count: ours.length, own_median_s: round(median(ours), 3) },
    comparison: comparable ? { own_minus_rival_s: delta, meaning: delta > 0.15 ? 'rival_faster' : delta < -0.15 ? 'own_faster' : 'even' } : { status: 'unconfirmed', reason: theirs.length < 2 ? 'not_enough_rival_laps' : 'not_enough_own_laps' },
    unknown: ['rival_fuel', 'rival_tyres', 'rival_pit_plan', 'cars_outside_observed_scope'] };
}

function preparePit(ctx, input) {
  const add = input.add_fuel_l ?? ctx.reference?.add_fuel_l ?? null;
  if (add === null) return error('missing_data', { missing: ['calculated_add_fuel'] });
  const set = Math.ceil(add - 1e-9);
  return { ok: true, ...envelope(ctx, 'prepare_pit_fuel_setting'),
    // 許可容量が未取得なら設定値を作らない（必要量だけを返す）。
    proposal: { add_fuel_l: round(add), set_fuel_l: ctx.capacity_l === null ? null : set, source: input.add_fuel_l === undefined ? 'canonical_calculation_reference' : 'requested_amount' },
    capacity: ctx.capacity_l === null ? { status: 'unverified' } : set > ctx.capacity_l ? { status: 'exceeds', limit_l: round(ctx.capacity_l) } : { status: 'within_session_limit', limit_l: round(ctx.capacity_l), note: '入庫時の残量と合わせた上限は未確認' },
    execution: { status: 'not_connected', nothing_was_set: true, requires: 'driver_approval_and_sim_readback' } };
}

const RUN = { finish_fuel_scenario: finishScenario, rival_pace: rivalPace, prepare_pit_fuel_setting: preparePit };

function execute(name, input, ctx, now = Date.now()) {
  const def = DEFINITIONS.find(d => d.name === name);
  if (!def) return error('unknown_tool');
  const bad = checkInput(def, input);
  if (bad) return error('invalid_arguments', { detail: bad });
  if (!ctx || !ctx.available) return error((ctx && ctx.reason) || 'facts_unavailable');
  if (now > ctx.valid_until_ms + LIMITS.timeoutMs) return error('facts_expired');
  try { return RUN[name](ctx, input); } catch (e) { return error('tool_failed'); }
}

// 返答の数値検査（Desktop）に渡す、ツール結果に実在する数値。単位ごと。仮定として渡した値も含む。
function evidenceNumbers(results) {
  const sets = { litre: new Set(), lap: new Set(), sec: new Set(), pos: new Set() };
  const add = (set, v) => { if (!finite(v)) return; for (const x of [v, Math.abs(v), round(v, 1), round(Math.abs(v), 1), round(v, 2), round(Math.abs(v), 2), Math.round(Math.abs(v))]) sets[set].add(String(x)); };
  const walk = (v, key) => {
    if (Array.isArray(v)) return v.forEach(x => walk(x, key));
    if (object(v)) return Object.entries(v).forEach(([k, x]) => walk(x, k));
    if (!finite(v)) return;
    if (/_l$|_l_per_lap$/.test(key)) add('litre', v);
    else if (key === 'shortage_laps') { add('lap', v); add('lap', Math.ceil(v)); add('lap', Math.floor(v)); }
    else if (/^(?:current_lap|crossings_to_finish|crossings_upper|laps_left|lap|rival_lap_count|own_lap_count)$/.test(key)) add('lap', v);
    else if (/_s$/.test(key) && !/session_time_s|age_s/.test(key)) add('sec', v);
    else if (/class_position|class_pos/.test(key)) add('pos', v);
  };
  for (const r of results) if (r && r.ok) walk(r, '');
  return Object.fromEntries(Object.entries(sets).map(([k, s]) => [k, [...s]]));
}

// 返答の数値検査で根拠とする値：ツールの結果・質問の仮定を計算した結果・走行中の指示に載る観測値。
function allowedNumbers(ctx, results) {
  const current = execute('finish_fuel_scenario', {}, ctx, ctx.built_at_ms);
  const observed = { ok: true, fuel_l: ctx.facts.fuel_l, current_lap: ctx.facts.current_lap, crossings_to_finish: ctx.finish.crossings, crossings_upper: ctx.finish.upper,
    avg_fuel_per_lap_l: ctx.reference?.avg_fuel_per_lap_l, reserve_l: ctx.reference?.reserve_l, add_fuel_l: ctx.reference?.add_fuel_l, capacity_l: ctx.capacity_l, ...(ctx.observed_aux || {}) };
  const sets = evidenceNumbers([observed, current, ...results]);
  return sets;
}

// 発話に含まれる仮定を、道具の呼び出しに直す（LLMが道具を呼ばなかった／返答が使えない時の根拠）。読めなければ null。
function plannedCall(text, ctx) {
  const t = String(text || '').normalize('NFKC');
  const car = t.match(/(\d{1,3})\s*番|カーナンバー\s*(\d{1,3})|[#]\s*(\d{1,3})|car\s*(?:number\s*)?#?(\d{1,3})/i);
  if (car && /ペース|速[いさく]|遅[いさく]|タイム|ラップ|pace|lap|faster|slower|quick/i.test(t)) return { name: 'rival_pace', input: { car_number: car[1] || car[2] || car[3] || car[4] } };
  // 割合・周回の数は量(L)ではない。読めない仮定は作らない（誤った前提で計算しない）。
  const amount = '(\\d+(?:\\.\\d+)?)(?![\\d.])(?!\\s*(?:割|%|パーセント|周|ラップ|laps?|percent))\\s*(?:L|リットル|リッター|litres?|liters?)?';
  if (/(?:給油|燃料)[^。]{0,12}案|prepare|propose|draft/i.test(t)) { const m = t.match(/(\d+(?:\.\d+)?)\s*(?:L|リットル|リッター)/i); return { name: 'prepare_pit_fuel_setting', input: m ? { add_fuel_l: Number(m[1]) } : {} }; }
  const add = t.match(new RegExp(amount + '[^。0-9]{0,4}(?:足し|足せ|入れ|積|追加|給油)', 'i')) || t.match(/\badd(?:ed|ing)?\s+(\d+(?:\.\d+)?)(?![\d.])(?!\s*(?:%|percent|laps?))/i);
  const input = {};
  if (add) input.add_fuel_l = Number(add[1]);
  const to = t.match(/(?:燃費|消費)[^0-9。]{0,8}(\d+(?:\.\d+)?)\s*(?:L|リットル)?\s*(?:\/周)?\s*(?:に|で|まで|なら|だと|だった)/);
  const by = t.match(new RegExp(amount + '[^。0-9]{0,4}(?:節約|落と|下げ|減ら|抑え)', 'i')) || t.match(/\bsav\w*\s+(\d+(?:\.\d+)?)(?![\d.])(?!\s*(?:%|percent|laps?))/i);
  const ref = ctx?.reference?.avg_fuel_per_lap_l;
  if (to) input.burn_l_per_lap = Number(to[1]);
  else if (by && finite(ref) && Number(by[1]) < ref * 0.5) input.burn_l_per_lap = round(ref - Number(by[1]), 3);
  if (!Object.keys(input).length) return null;
  return { name: 'finish_fuel_scenario', input };
}

// 返答を話せない時に、ツールの結果から直接伝える短い返答。結果も代案も無ければ null。
function summarize(result, call, lang) {
  if (!result) return null;
  const ja = lang !== 'en';
  const car = call?.input?.car_number;
  if (!result.ok) {
    if (result.error === 'target_not_observed') return ja ? `${car ? car + '番' : 'その車'}はまだ観測できていないの。番号を確かめるか、前か後ろの車なら比べられるよ。` : `I haven't observed ${car ? 'car ' + car : 'that car'} yet. Check the number, or I can compare the car ahead or behind.`;
    if (result.error === 'target_ambiguous') return ja ? `${car ? car + '番' : 'その番号'}の車が複数いるの。クラス順位で教えて。` : 'More than one car matches. Give me the class position.';
    if (result.error === 'missing_data') {
      const names = { current_fuel: ['現在の燃料', 'current fuel'], fuel_per_lap: ['1周の燃費', 'fuel per lap'], laps_to_finish: ['残り周回', 'laps to the finish'], rival_observations: ['他車の観測', 'rival laps'], own_class_position: ['自分のクラス順位', 'your class position'], calculated_add_fuel: ['必要な給油量', 'the amount to add'] };
      const list = (result.missing || []).map(m => (names[m] || [m, m])[ja ? 0 : 1]).join(ja ? '・' : ', ');
      return ja ? `${list}がまだ届いていないから計算できないの。仮の数字を言ってくれれば試算するよ。` : `I can't calculate it yet: missing ${list}. Give me an assumed figure and I'll work it out.`;
    }
    return null;
  }
  if (result.tool === 'finish_fuel_scenario') {
    const a = result.assumptions, x = result.result, assumed = a.burn_source === 'assumed' || a.add_fuel_l > 0;
    const head = ja ? (assumed ? `仮定の${a.burn_source === 'assumed' ? `燃費${a.burn_l_per_lap}L` : ''}${a.add_fuel_l > 0 ? `追加${a.add_fuel_l}L` : ''}なら、` : `今の実測${a.burn_l_per_lap}Lだと、`)
      : (assumed ? `With ${a.burn_source === 'assumed' ? `${a.burn_l_per_lap} litres per lap` : ''}${a.add_fuel_l > 0 ? ` ${a.add_fuel_l} litres added` : ''}, ` : `At the measured ${a.burn_l_per_lap} litres per lap, `);
    let body = x.shortage_l > 0 ? (ja ? `ゴールで約${x.shortage_l.toFixed(1)}L足りない推定。1周あたりあと${x.save_per_lap_l}Lの節約が必要。` : `about ${x.shortage_l.toFixed(1)} litres short at the flag; save ${x.save_per_lap_l} litres a lap.`)
      : (ja ? `ゴールで約${x.fuel_at_finish_l.toFixed(1)}L残る推定。` : `about ${x.fuel_at_finish_l.toFixed(1)} litres left at the flag.`);
    if (x.shortage_l === 0 && x.if_one_more_lap && x.if_one_more_lap.shortage_l > 0) body += ja ? '周が1つ増えると足りない。' : ' One extra lap would leave us short.';
    if (result.capacity.status === 'exceeds_if_added_now') body += ja ? 'ただし許可容量を超える。' : ' That exceeds the session limit.';
    return head + body;
  }
  if (result.tool === 'rival_pace') {
    const t = result.target, o = result.observed, who = t.car_number ? (ja ? `${t.car_number}番` : `Car ${t.car_number}`) : (ja ? `クラス${t.class_position}位の車` : `The class P${t.class_position} car`);
    if (!o.rival_lap_count) return ja ? `${who}の新しいラップはまだ観測できていないの。` : `${who}: no recent laps observed yet.`;
    const base = ja ? `${who}は直近${o.rival_lap_count}周の中央値${o.rival_median_s}秒。` : `${who}: median ${o.rival_median_s} seconds over the last ${o.rival_lap_count}.`;
    const d = result.comparison.own_minus_rival_s;
    return base + (d === undefined ? (ja ? '比較はまだ未確認。' : ' Comparison not confirmed yet.')
      : Math.abs(d) <= 0.15 ? (ja ? '自分と互角。' : ' About even with you.')
        : ja ? `相手が${Math.abs(d)}秒${d > 0 ? '速い' : '遅い'}。` : ` They are ${Math.abs(d)} seconds ${d > 0 ? 'faster' : 'slower'}.`);
  }
  if (result.tool === 'prepare_pit_fuel_setting') {
    const p = result.proposal;
    return p.set_fuel_l === null ? (ja ? `必要な追加は約${p.add_fuel_l}Lだけど、このセッションの給油上限が取れていないので設定値は出せないの。` : `About ${p.add_fuel_l} litres are needed, but the session limit is unknown, so I won't give a setting.`)
      : (ja ? `給油は${p.set_fuel_l}Lの案。まだ何も設定していないの。` : `Proposal: ${p.set_fuel_l} litres. Nothing has been set.`);
  }
  return null;
}

// 返答の検査へ渡す根拠と、代わりに話す短い返答。results は往復で実行した結果。
function replyEvidence(ctx, results, text, lang) {
  const planned = plannedCall(text, ctx);
  const plannedResult = planned ? execute(planned.name, planned.input, ctx, ctx.built_at_ms) : null;
  const ok = results.find(r => r.ok);
  const chosen = ok || (plannedResult && plannedResult.ok ? plannedResult : null) || results[0] || plannedResult;
  return { numbers: allowedNumbers(ctx, [...results, ...(plannedResult ? [plannedResult] : [])]), summary: summarize(chosen, planned, lang) };
}

function guidance(lang) {
  return lang === 'ja'
    ? '\n\n━━ ツール ━━\nいま届いている値で答えられる時は、そのまま答える。仮定の比較・特定の車の最近のペース・給油設定の案が必要な時だけツールを使う。ツールの結果は推定で、仮定と「分からないこと」を短く添える。失敗や欠損は、分かる範囲の見立てと次の行動に変える。対象の車が一つに決まらない時だけ聞き返す。給油設定の案は何も設定していないので「入れた」「セットした」と言わない。調べている実況はしない。返答は短い2〜3文。'
    : '\n\n━━ TOOLS ━━\nAnswer directly when the values you already have are enough. Use a tool only to compare an assumption, read one rival\'s recent pace, or prepare a fuel setting proposal. Results are estimates: name the assumption and what is unknown. Turn a failure or missing data into the best read and the next action. Ask back only when the target car is ambiguous. A prepared proposal sets nothing, so never say it is set. Do not narrate looking things up. Reply in 2-3 short sentences.';
}

// provider の stream（Anthropic 形式）を受けて、ツール往復を終えた**最後の返答だけ**を同じ形式で流す。
//   途中の文は最終判断ではないので流さない。回数・呼出数・時間に上限。取消（signal）は provider へ伝わる。
async function* conversation({ create, params, context, signal, trace, now = () => Date.now() }) {
  const started = now();
  let messages = params.messages.slice();
  const usage = { input_tokens: 0, output_tokens: 0, cache_read_input_tokens: 0, cache_creation_input_tokens: 0 };
  const results = [], done = new Map();
  for (let roundNo = 0; roundNo <= LIMITS.maxRounds; roundNo++) {
    const allow = roundNo < LIMITS.maxRounds && now() - started < LIMITS.timeoutMs;
    // 全体の時間上限。超えたら完成していない返答として扱う（呼び出し側の「完結しなかった」返しになる）。
    const limit = AbortSignal.timeout(Math.max(1, LIMITS.timeoutMs - (now() - started)));
    const blocks = []; const deltas = []; let stop = null, stopped = false, roundUsage = {};
    try {
    const stream = await create({ ...params, messages, tools: DEFINITIONS, ...(allow ? {} : { tool_choice: { type: 'none' } }) }, { signal: signal ? AbortSignal.any([signal, limit]) : limit });
    for await (const event of stream) {
      if (signal && signal.aborted) return;
      if (event.type === 'message_start') roundUsage = { ...event.message.usage };
      else if (event.type === 'content_block_start') blocks[event.index ?? blocks.length] = { ...event.content_block, json: '' };
      else if (event.type === 'content_block_delta') {
        const i = event.index ?? Math.max(0, blocks.length - 1);
        if (event.delta.type === 'text_delta') { if (!blocks[i]) blocks[i] = { type: 'text', text: '' }; blocks[i].text = (blocks[i].text || '') + event.delta.text; deltas.push(event.delta.text); }
        else if (event.delta.type === 'input_json_delta' && blocks[i]) blocks[i].json += event.delta.partial_json;
      } else if (event.type === 'message_delta') { if (event.delta?.stop_reason) stop = event.delta.stop_reason; if (event.usage) roundUsage = { ...roundUsage, output_tokens: event.usage.output_tokens }; }
      else if (event.type === 'message_stop') stopped = true;
    }
    } catch (e) {
      if (!limit.aborted || (signal && signal.aborted)) throw e;
      if (trace) trace({ round: roundNo + 1, tool: null, ok: false, error: 'timeout', snapshot_id: null });
      yield { type: 'pitwall_tool_results', results };
      yield { type: 'message_start', message: { usage: { ...usage, output_tokens: 0 } } };
      yield { type: 'message_delta', delta: { stop_reason: 'max_tokens' }, usage: { output_tokens: usage.output_tokens } };
      return;
    }
    for (const k of Object.keys(usage)) usage[k] += Number(roundUsage[k]) || 0;
    const calls = blocks.filter(b => b && b.type === 'tool_use');
    if (stop === 'tool_use' && calls.length && allow) {
      const content = blocks.filter(Boolean).map(b => {
        if (b.type !== 'tool_use') return { type: 'text', text: b.text || '' };
        let input = {}; let bad = false;
        try { input = b.json ? JSON.parse(b.json) : (b.input || {}); } catch (e) { bad = true; }
        b.parsed = input; b.bad = bad;
        return { type: 'tool_use', id: b.id, name: b.name, input };
      }).filter(b => b.type !== 'text' || b.text);
      const replies = calls.map((c, n) => {
        const key = c.name + '|' + JSON.stringify(c.parsed);
        const out = n >= LIMITS.maxCallsPerRound ? error('too_many_calls') : c.bad ? error('invalid_arguments', { detail: 'json' })
          : done.has(key) ? done.get(key) : execute(c.name, c.parsed, context, now());
        if (!done.has(key) && !c.bad && n < LIMITS.maxCallsPerRound) { done.set(key, out); results.push(out); }
        if (trace) trace({ round: roundNo + 1, tool: c.name, ok: !!out.ok, error: out.error || null, snapshot_id: out.snapshot_id || null });
        return { type: 'tool_result', tool_use_id: c.id, content: JSON.stringify(out), ...(out.ok ? {} : { is_error: true }) };
      });
      messages = [...messages, { role: 'assistant', content }, { role: 'user', content: replies }];
      continue;
    }
    yield { type: 'pitwall_tool_results', results };
    yield { type: 'message_start', message: { usage: { ...usage, output_tokens: 0 } } };
    // 上限を超えてなおツールを求めた返答は完成していないので、本文を流さない。
    if (stop !== 'tool_use') for (const text of deltas) yield { type: 'content_block_delta', delta: { type: 'text_delta', text } };
    yield { type: 'message_delta', delta: { stop_reason: stop === 'tool_use' ? 'max_tokens' : stop }, usage: { output_tokens: usage.output_tokens } };
    if (stopped) yield { type: 'message_stop' };
    return;
  }
}

module.exports = { SCHEMA_VERSION, LIMITS, DEFINITIONS, buildContext, execute, evidenceNumbers, replyEvidence, plannedCall, summarize, guidance, needsTool, conversation };
