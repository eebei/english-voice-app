#!/usr/bin/env node
'use strict';
// B314 Tool Use（Owner GO 2026-11-29）：定義 → tool_use → 引数と対象の検証 → 正本の計算 → tool_result → 最終返答 → 数値検査。
//   前半：道具と往復を直接（独立に手計算した期待値）。後半：実renderer → 実server.js(子プロセス・実HTTP) → 保存応答(偽SDK) → 実speak。
//   外部API 0件。未検証: 実LLMがツールを選ぶか・言い換えの正しさ・実音声・実走・費用。
const fs = require('fs'), os = require('os'), path = require('path');
const { spawn } = require('child_process');
const T = require('./pitwall-tools.js');
const E = require('./desktop/tool-evidence.js');
const H = require('./tests-fullrenderer-harness.js');
const ROOT = __dirname;
let pass = 0, fail = 0;
const ck = (n, ok, d) => { (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + n + (ok ? '' : ' -> ' + JSON.stringify(d === undefined ? null : d).slice(0, 900))); ok ? pass++ : fail++; };
const NOW = 1_000_000_000;
const rc = (over = {}) => ({ generated_at: NOW, race_identity: { race_instance_id: 'sub:1', session_num: 2, driver_id: 7 }, freshness: { available: true, canonical_snapshot_id: 'e:1', session_time_s: 50 },
  current_facts: { available: true, fuel_level_l: 14.2, current_lap: 20, lap_dist_pct: 0, finish: { available: true, remaining_sf_crossings: 5 } },
  calculation_references: { fuel_strategy: { source_valid: true, age_s: 2, value: { avg_fuel_per_lap: 2.4, reserve_l: 2, add_fuel_l: 6.3, crossings_upper: 6 } } }, ...over });
const data = (over = {}) => ({ race_instance_id: 'sub:1', session_num: 2, effective_fuel_capacity_l: 50, rivals: { race_instance_id: 'sub:1', session_num: 2, self_class_pos: 4,
  self_laps: [{ lap: 18, lap_time_s: 91.0, age_s: 100 }, { lap: 19, lap_time_s: 91.4, age_s: 10 }],
  cars: [{ car_idx: 3, car_number: '12', class_pos: 3, gap_s: 1.8, seen_age_s: 1, laps: [{ lap: 17, lap_time_s: 80.0, age_s: 900 }, { lap: 18, lap_time_s: 90.6, age_s: 100 }, { lap: 19, lap_time_s: 90.8, age_s: 10 }] },
    { car_idx: 5, car_number: '23', class_pos: 5, gap_s: -2.1, seen_age_s: 1, laps: [{ lap: 19, lap_time_s: 92.0, age_s: 10 }] },
    { car_idx: 9, car_number: '12', class_pos: 8, gap_s: -9, seen_age_s: 1, laps: [] }] }, ...over });
const ctx = (r, d) => T.buildContext({ raceContext: r === undefined ? rc() : r, toolData: d === undefined ? data() : d, now: NOW });
const run = (name, input, c = ctx()) => T.execute(name, input, c, NOW + 100);

// ── 道具 ──
{ const a = run('finish_fuel_scenario', {});
  ck('U1 例A：燃料14.2・消費2.4・残り5回 → ゴールで2.2L、予備2Lなら残0.2L（独立計算）', a.ok && a.result.fuel_at_finish_l === 2.2 && a.result.after_reserve_l === 0.2 && a.result.shortage_l === 0 && a.assumptions.burn_source === 'measured_reference', a);
  const b = run('finish_fuel_scenario', { reserve_l: 4 });
  ck('U2 同じ条件で残したい量4L → 1.8L不足（燃料が届くことと目標を分ける）', b.ok && b.result.after_reserve_l === -1.8 && b.assumptions.reserve_source === 'assumed', b.result);
  ck('U3 1周増える側（6回）は別に返す：14.2−2.4×6＝−0.2L', a.result.if_one_more_lap && a.result.if_one_more_lap.fuel_at_finish_l === -0.2, a.result.if_one_more_lap);
  ck('U4 結果にレース・session・snapshot・時刻・期限・仮定・未考慮を持つ', a.race_instance_id === 'sub:1' && a.session_num === 2 && a.snapshot_id === 'e:1' && a.observed_at_ms === NOW && a.valid_until_ms > NOW && a.schema_version === T.SCHEMA_VERSION && a.not_modelled.includes('pit_timing') && a.observed.crossings_source === 'canonical_finish', a);
  const c = run('finish_fuel_scenario', { burn_l_per_lap: 3.0, add_fuel_l: 40 });
  ck('U5 仮定の燃費と給油量：14.2＋40−3.0×5＝39.2L。上限50Lを超える追加は不可と示す', c.ok && c.result.fuel_at_finish_l === 39.2 && c.capacity.status === 'exceeds_if_added_now' && c.assumptions.burn_source === 'assumed', c);
  ck('U6 許可容量が未取得なら unverified（満タン扱いにしない）', run('finish_fuel_scenario', {}, ctx(rc(), data({ effective_fuel_capacity_l: null }))).capacity.status === 'unverified');
  const noRef = rc({ calculation_references: { fuel_strategy: null } });
  const m = run('finish_fuel_scenario', {}, ctx(noRef));
  ck('U7 燃費が無ければ欠損を返す（作らない）。仮定を渡せば計算する', m.ok === false && m.error === 'missing_data' && m.missing.includes('fuel_per_lap') && run('finish_fuel_scenario', { burn_l_per_lap: 2.0 }, ctx(noRef)).ok === true, m);
  const nof = rc({ current_facts: { available: true, fuel_level_l: 14.2, current_lap: 20, lap_dist_pct: 0, finish: { available: false, remaining_sf_crossings: null } }, calculation_references: { fuel_strategy: null } });
  ck('U8 残り周回の正本が無ければ計算しない', run('finish_fuel_scenario', { burn_l_per_lap: 2 }, ctx(nof)).missing?.includes('laps_to_finish'));
  ck('U9 引数の誤り（未知の項目・範囲外・型）はエラー', run('finish_fuel_scenario', { laps: 3 }).error === 'invalid_arguments' && run('finish_fuel_scenario', { burn_l_per_lap: 0 }).error === 'invalid_arguments' && run('finish_fuel_scenario', { add_fuel_l: '5' }).error === 'invalid_arguments' && run('shell', {}).error === 'unknown_tool');
  ck('U10 事実が使えない／期限切れ', T.execute('finish_fuel_scenario', {}, ctx(null), NOW).ok === false && T.execute('finish_fuel_scenario', {}, ctx(), NOW + 120000).error === 'facts_expired');
  const r = run('rival_pace', { car_number: '23' });
  ck('U11 番号で一意なら観測を返し、周が足りなければ比較は未確認', r.ok && r.target.class_position === 5 && r.comparison.status === 'unconfirmed' && r.comparison.reason === 'not_enough_rival_laps' && r.unknown.includes('rival_pit_plan'), r);
  const dup = run('rival_pace', { car_number: '12' });
  ck('U12 同じ番号が2台なら対象を決めない（候補を返す）', dup.error === 'target_ambiguous' && dup.candidates.length === 2, dup);
  const ahead = run('rival_pace', { relation: 'ahead' });
  ck('U13 すぐ前の車：古い周（15分前）を使わず中央値90.7秒、自分91.2秒 → 相手が0.5秒速い', ahead.ok && ahead.target.car_number === '12' && ahead.observed.rival_median_s === 90.7 && ahead.observed.own_median_s === 91.2 && ahead.comparison.own_minus_rival_s === 0.5 && ahead.comparison.meaning === 'rival_faster', ahead);
  ck('U14 指定は1つだけ・観測外は見つからないと返す', run('rival_pace', {}).error === 'specify_exactly_one_target' && run('rival_pace', { car_number: '99' }).error === 'target_not_observed');
  ck('U15 別のレースの受信データは使わない', run('rival_pace', { car_number: '23' }, ctx(rc(), data({ race_instance_id: 'sub:9' }))).error === 'missing_data');
  const p = run('prepare_pit_fuel_setting', {});
  ck('U16 設定は案だけ：正本の追加6.3L→7L、何も設定していない・承認と読み返しが必要', p.ok && p.proposal.set_fuel_l === 7 && p.execution.nothing_was_set === true && p.execution.status === 'not_connected' && p.capacity.status === 'within_session_limit', p);
  ck('U17 上限を超える案は超えると示す', run('prepare_pit_fuel_setting', { add_fuel_l: 60 }).capacity.status === 'exceeds');
  const n = T.evidenceNumbers([a, ahead]);
  ck('U18 返答の根拠の数値は単位ごと', n.litre.includes('2.2') && n.sec.includes('90.7') && n.lap.includes('5') && !n.litre.includes('90.7') && n.pos.includes('3'), n);
  const ev = E.parse(Buffer.from(JSON.stringify({ race_instance_id: 'sub:1', session_num: 2, valid_until_ms: NOW + 1000, numbers: n })).toString('base64'), { race_instance_id: 'sub:1', session_num: 2 }, NOW, b => Buffer.from(b, 'base64').toString());
  ck('U19 根拠にある数値だけを伏せる（別の数値・別の単位は残す）', E.mask('ゴールで2.2L、相手は90.7秒。7.9L足りない、2.2秒差。', ev) === 'ゴールで〓L、相手は〓秒。7.9L足りない、2.2秒差。'.replace('2.2秒', n.sec.includes('2.2') ? '〓秒' : '2.2秒'), E.mask('ゴールで2.2L、相手は90.7秒。7.9L足りない、2.2秒差。', ev));
  const bad = (race, now) => E.parse(Buffer.from(JSON.stringify({ race_instance_id: 'sub:1', session_num: 2, valid_until_ms: NOW + 1000, numbers: n })).toString('base64'), race, now, b => Buffer.from(b, 'base64').toString());
  ck('U20 別のレース・期限切れ・壊れた根拠は使わない', bad({ race_instance_id: 'sub:2', session_num: 2 }, NOW) === null && bad({ race_instance_id: 'sub:1', session_num: 2 }, NOW + 5000) === null && E.parse('!!', { race_instance_id: 'sub:1', session_num: 2 }, NOW, x => x) === null);
  for (const [t, want] of [['もし燃費を2.3Lに落とせたらゴールまで足りる？', true], ['燃料が3L足りない場合は届く？', true], ['23番の車のペースはどう？', true], ['給油設定の案を作って', true], ['what if we save 0.2 litres of fuel', true],
    ['もしかして燃料2L足りない？', false], ['あと3周なら燃料足りる？', false], ['燃料節約すれば足りる？', false], ['次の周でピットに入れれば燃料足りる？', false], ['もし燃料が足りなかったらどうする？', false],
    ['もしもし、燃料2.0しかない', false], ['燃費を2割落とせたらゴールまで届く？', true], ['給油を30L入れたら燃料足りる？', true], ['燃料あと何周？', false], ['次のピットで20リットル入れて', false], ['後ろの方がペース速い？', false], ['ボックスはいつ？', false], ['調子どう？', false]]) ck('U21 ツールを使う発話の判定：' + t, T.needsTool(t) === want, T.needsTool(t));
}

// 質問の仮定の読み取り：量(L)だけを仮定にする。割合・周回の数を燃費にしない。
{ const at = (t, ref) => T.plannedCall(t, { reference: { avg_fuel_per_lap_l: ref } });
  const unread = ['燃費を2割落とせたらゴールまで届く？', '燃費を2%下げたら足りる燃料は？', 'もし燃費を2周分節約したら足りる？', 'what if we save 2 percent of fuel', '燃料を1割節約できたら届く？'];
  ck('U22 割合・周回の仮定は計算しない（読めない仮定を作らない）', unread.every(t => at(t, 5) === null && at(t, 2.4) === null), unread.map(t => [t, at(t, 5)]));
  const read = [['燃料を0.2L節約できたら届く？', { burn_l_per_lap: 4.8 }], ['燃費2.0Lに抑えたら足りる？', { burn_l_per_lap: 2 }], ['給油を30L入れたら燃料足りる？', { add_fuel_l: 30 }], ['燃料を3L足したら届くかな', { add_fuel_l: 3 }], ['燃費を2割落としたとして、給油30L足したら？', { add_fuel_l: 30 }], ['what if we save 0.2 litres of fuel', { burn_l_per_lap: 4.8 }]];
  ck('U23 量(L)の仮定は読む（併記された割合は使わない）', read.every(([t, want]) => JSON.stringify(at(t, 5)?.input) === JSON.stringify(want)), read.map(([t]) => [t, at(t, 5)?.input])); }

// ── 往復 ──
function fake(rounds, log) { let n = 0; return async (params, opt) => { log.push({ params, opt }); const r = rounds[Math.min(n++, rounds.length - 1)];
  return (async function* () { if (r.hang) await new Promise((res, rej) => { opt.signal.addEventListener('abort', () => rej(Object.assign(new Error('aborted'), { name: 'AbortError' }))); setTimeout(res, 20000); });
    yield { type: 'message_start', message: { usage: { input_tokens: 10, output_tokens: 0 } } };
    if (r.text) yield { type: 'content_block_delta', index: 0, delta: { type: 'text_delta', text: r.text } };
    for (const [i, c] of (r.calls || []).entries()) { yield { type: 'content_block_start', index: i + 1, content_block: { type: 'tool_use', id: c.id || 't' + i, name: c.name, input: {} } };
      yield { type: 'content_block_delta', index: i + 1, delta: { type: 'input_json_delta', partial_json: c.raw ?? JSON.stringify(c.input || {}) } }; yield { type: 'content_block_stop', index: i + 1 }; }
    yield { type: 'message_delta', delta: { stop_reason: r.calls ? 'tool_use' : 'end_turn' }, usage: { output_tokens: 5 } }; yield { type: 'message_stop' }; })(); }; }
async function drive(rounds, extra = {}) { const log = [], trace = [], out = [];
  for await (const e of T.conversation({ create: fake(rounds, log), params: { model: 'm', max_tokens: 100, system: 's', messages: [{ role: 'user', content: 'q' }], stream: true }, context: ctx(), trace: t => trace.push(t), now: () => NOW + 100, ...extra })) out.push(e);
  return { log, trace, out, text: out.filter(e => e.delta?.type === 'text_delta').map(e => e.delta.text).join(''), results: out.find(e => e.type === 'pitwall_tool_results')?.results || [], stop: out.find(e => e.type === 'message_delta')?.delta.stop_reason }; }

(async () => {
  const a = await drive([{ text: '調べるね。', calls: [{ name: 'finish_fuel_scenario', id: 'A', input: {} }, { name: 'rival_pace', id: 'B', input: { relation: 'ahead' } }] }, { text: '最終の返答。' }]);
  const second = a.log[1].params.messages;
  ck('R1 途中の文は流さず、最後の返答だけ流す', a.text === '最終の返答。' && a.stop === 'end_turn', a.text);
  ck('R2 assistantの内容を保ち、直後に tool_use_id 対応の tool_result を返す', second[1].role === 'assistant' && second[1].content[0].text === '調べるね。' && second[1].content.filter(c => c.type === 'tool_use').length === 2 && second[2].role === 'user' && second[2].content.map(c => c.tool_use_id).join() === 'A,B' && JSON.parse(second[2].content[0].content).ok === true && a.results.length === 2, second);
  ck('R3 使用量は往復の合計', a.out.find(e => e.type === 'message_start').message.usage.input_tokens === 20);
  const loop = await drive([{ calls: [{ name: 'finish_fuel_scenario' }] }]);
  ck('R4 往復は上限まで：最後は道具を禁じ、なお求めた返答は未完成として本文を流さない', loop.log.length === T.LIMITS.maxRounds + 1 && loop.log.at(-1).params.tool_choice?.type === 'none' && loop.text === '' && loop.stop === 'max_tokens', [loop.log.length, loop.stop]);
  const many = await drive([{ calls: [0, 1, 2, 3].map(i => ({ id: 'c' + i, name: 'finish_fuel_scenario', input: { add_fuel_l: i } })) }, { text: 'ok。' }]);
  const res = many.log[1].params.messages[2].content;
  ck('R5 呼出数の上限を超えた分も is_error で必ず応答する', res.length === 4 && res[3].is_error === true && /too_many_calls/.test(res[3].content), res);
  const bad = await drive([{ calls: [{ name: 'finish_fuel_scenario', raw: '{broken' }, { id: 'u', name: 'nope', input: {} }] }, { text: 'ok。' }]);
  ck('R6 壊れた引数・未知の道具は is_error', bad.log[1].params.messages[2].content.every(c => c.is_error === true), bad.log[1].params.messages[2].content);
  const dup = await drive([{ calls: [{ id: 'x', name: 'prepare_pit_fuel_setting' }, { id: 'y', name: 'prepare_pit_fuel_setting' }] }, { text: 'ok。' }]);
  ck('R7 同じ呼出しは一度だけ実行し、両方に同じ結果を返す', dup.results.length === 1 && dup.log[1].params.messages[2].content.length === 2, dup.results.length);
  const ac = new AbortController(); ac.abort();
  const cancelled = await drive([{ text: 'x' }], { signal: ac.signal }).catch(e => ({ out: [], err: e.name }));
  ck('R8 取消済みなら何も流さない', (cancelled.out || []).every(e => !e.delta?.text), cancelled);
  const slow = await drive([{ hang: true }], { now: (() => { let n = NOW; return () => n; })() , context: ctx() }).catch(e => ({ err: e.message }));
  ck('R9 時間の上限で打ち切り、未完成として扱う（例外にしない）', slow.stop === 'max_tokens' && slow.text === '', slow.err || slow.stop);

  // ── 実renderer → 実server ──
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'b314tool-')); const queue = path.join(dir, 'queue'); fs.mkdirSync(queue);
  const capture = path.join(dir, 'system.jsonl'); const port = 35000 + Math.floor(Math.random() * 2000);
  const child = spawn(process.execPath, ['-r', path.join(ROOT, 'tests-wo001-anthropic-stream-stub-preload.js'), 'server.js'], { cwd: ROOT, env: { ...process.env, PORT: String(port), ANTHROPIC_API_KEY: 'sk-test-local-stub', DATABASE_URL: '', JWT_SECRET: '', STRIPE_SECRET_KEY: '', WO019_SDK_QUEUE_DIR: queue, WO014_SYSTEM_CAPTURE_FILE: capture } });
  const logs = []; child.stdout.on('data', d => logs.push(String(d))); child.stderr.on('data', d => logs.push(String(d)));
  try {
    await new Promise((res, rej) => { const t = setTimeout(() => rej(new Error('server start timeout')), 20000); child.stdout.on('data', d => { if (String(d).includes('is running')) { clearTimeout(t); res(); } }); child.on('exit', c => rej(new Error('server exit ' + c + logs.join('').slice(-1500)))); });
    let seq = 0;
    const queueRounds = (forUserText, rounds) => fs.writeFileSync(path.join(queue, String(++seq).padStart(3, '0') + '-r.json'), JSON.stringify({ forUserText, rounds }));
    const captured = () => (fs.existsSync(capture) ? fs.readFileSync(capture, 'utf8').split('\n').filter(Boolean).map(l => JSON.parse(l)) : []);
    const h = H.boot({ root: ROOT, chatForward: 'http://127.0.0.1:' + port, localStorage: { pw_auth_user: { id: 'u1' }, pw_auth_token: 'tok-u1' }, user: { id: 'u1', isMember: true, displayName: 'T' } });
    await h.sleep(300);
    const RID = 'sub:90368840';
    h.enterRace({ race: RID, track: 'Sebring International Raceway', car: 'Mercedes-AMG GT3 2020' }); h.set('voiceOn', true);
    await h.bridge({ type: 'session_info', data: { track: 'Sebring International Raceway', player_car_model: 'Mercedes-AMG GT3 2020', player_car_class: 'GT3', physical_tank_capacity_l: 100, session_fuel_limit_ratio: 0.5, effective_fuel_capacity_l: 50, current_session_type: 'Race', current_session_num: 2 } });
    let lap = 20, tick = 0;
    // 検査 2026-11-29 の条件：燃料8.0L・実測2.4L/周・S/F通過6回・周内0.5・許可50L。前との差2.4秒。
    const calc = { avg_fuel_per_lap: 2.4, strict_clean_avg_fuel_per_lap: 2.4, strict_clean_laps_sampled: 5, clean_laps_sampled: 5, measured_laps_sampled: 5, fuel_sample_basis: 'pit_excluded_measured', reserve_l: 0.5, estimated_crossings_to_finish: 6 };
    const send = () => h.live({ fuel_strategy: calc, gap_ahead: 2.4, gap_behind: 3.1, lap: 20, fuel: 8, cust_id: 7, session_type: 'Race', track: 'Sebring International Raceway', car_model: 'Mercedes-AMG GT3 2020', on_track: true, on_pit_road: false, class_pos: 4, last: lap % 2 ? 91.0 : 91.4, lap_valid_clean: true,
      competitors: [{ car_idx: 5, car_number: '23', class_pos: 5, gap_s: -2.1, last_lap_s: lap % 2 ? 92.0 : 92.4, lap, name: 'Real Name' },
        { car_idx: 6, car_number: '31', class_pos: 6, gap_s: -9.0, last_lap_s: 93.0, lap: 20, name: 'One Lap' }] }, { race: RID, lap: 20, fuel: 8, calc });
    await send(); lap = 21; await send();
    ck('E0 検査の受信が画面に届いている（照合番号つき）', h.w.eval('(lastTelemetry&&lastTelemetry.competitors||[]).length') === 2 && !!h.w.eval('buildToolData().rivals'), h.w.eval('JSON.stringify(buildToolData())'));
    const feed = setInterval(() => { try { send(); } catch (e) {} }, 700);
    async function finishAudio(n = 4) { for (let i = 0; i < n; i++) { await h.sleep(60); for (const a of h.state.audios) { try { a.finish(); } catch (e) {} } } }
    const spoken = () => h.diag(/UTTERANCE_FINAL/).filter(t => /outcome=spoken/.test(t)).map(t => (t.match(/tts_text="([^"]*)"/) || [])[1]);
    const ask = async (text, rounds) => { await finishAudio(3); if (rounds) queueRounds(text, rounds); const s0 = spoken().length, c0 = captured().length, b0 = h.state.chats.length, d0 = h.diag(/TOOL_USE|LOCAL_INTENT_ROUTE/).length;
      await h.say(text); await h.sleep(700); await finishAudio(10);
      return { spoken: spoken().slice(s0).join(''), calls: captured().slice(c0), body: h.state.chats.slice(b0).find(b => String(b.messages.at(-1).content) === text), diag: h.diag(/TOOL_USE|LOCAL_INTENT_ROUTE/).slice(d0).join(' ') }; };

    // 残り6回・周内0.5・燃料8L・仮定1.0L/周 → 8 − 1.0×5.5 ＝ 2.5L（独立計算）
    const q1 = 'もし燃費を1.0Lに落とせたらゴールまで足りる？';
    const s = await ask(q1, [{ chunks: ['調べるね。'], toolUse: [{ id: 'toolu_a', name: 'finish_fuel_scenario', input: { burn_l_per_lap: 1.0 } }] }, { chunks: ['燃費1.0Lなら、ゴールで約2.5L残る推定。'] }]);
    const toolResult = (s.calls[1]?.messages || []).at(-1)?.content?.[0];
    const parsed = toolResult ? JSON.parse(toolResult.content) : null;
    ck('E1 仮定の質問は定型で終わらず、道具の定義つきでLLMへ（現在値の定型回答を通らない）', !/LOCAL_INTENT_ROUTE/.test(s.diag) && s.body?.toolUse === true && s.calls.length === 2 && s.calls[0].tools.join() === T.DEFINITIONS.map(d => d.name).join() && /ツール/.test(s.calls[0].system), { diag: s.diag, n: s.calls.length });
    ck('E2 tool_result は正本の残り周回と周内位置で計算：2.5L・レース/session/snapshot付き', parsed && parsed.ok && parsed.result.fuel_at_finish_l === 2.5 && parsed.observed.crossings_to_finish === 6 && parsed.observed.lap_dist_pct === 0.5 && parsed.race_instance_id === RID && parsed.session_num === 2 && !!parsed.snapshot_id && parsed.capacity.limit_l === 50, parsed);
    ck('E3 根拠のある数値の返答はそのまま話す。途中の「調べるね」は話さない', s.spoken.includes('約2.5L残る推定') && !s.spoken.includes('調べるね') && /"evidence":true/.test(s.diag), { spoken: s.spoken, diag: s.diag });
    const q2 = 'もし燃費を1.2Lに落とせたらゴールまで足りる？';
    const w = await ask(q2, [{ toolUse: [{ name: 'finish_fuel_scenario', input: { burn_l_per_lap: 1.2 } }] }, { chunks: ['ゴールで約7.3L残る推定。'] }]);
    ck('E4 道具の結果に無い数値の返答は、従来どおり止める（検査を外していない）', !w.spoken.includes('7.3') && w.spoken.length > 0, w.spoken);
    const q3 = '23番の車のペースはどう？';
    const r = await ask(q3, [{ toolUse: [{ name: 'rival_pace', input: { car_number: '23' } }] }, { chunks: ['23番は中央値92.2秒で、自分が1.0秒速い。'] }]);
    const rr = (r.calls[1]?.messages || []).at(-1)?.content?.[0]; const rv = rr ? JSON.parse(rr.content) : null;
    ck('E5 番号で指した車：観測した周から比較し、他車の名前は送らない', rv && rv.ok && rv.comparison.own_minus_rival_s === -1 && rv.observed.rival_median_s === 92.2 && !/Real Name/.test(JSON.stringify(r.body?.toolData)) && r.spoken.includes('92.2秒'), { rv, spoken: r.spoken });
    const q4 = '給油設定の案を作って';
    const w0 = h.state.ws.length;
    const p = await ask(q4, [{ toolUse: [{ name: 'prepare_pit_fuel_setting', input: { add_fuel_l: 5 } }] }, { chunks: ['案は5L追加。まだ何も設定していないの。'] }]);
    const pr = (p.calls[1]?.messages || []).at(-1)?.content?.[0]; const pv = pr ? JSON.parse(pr.content) : null;
    // refuel_requirement は給油回数の設定値の定期同期（操作ではない）。案の後に計画・応答・BOXの指示が出ないこと。
    const commands = h.state.ws.slice(w0).map(m => { try { return JSON.parse(m).cmd; } catch (e) { return null; } }).filter(c => c && c !== 'refuel_requirement' && /plan|pit|fuel|strategy_response|box/i.test(c));
    ck('E6 設定案は案だけ。Bridgeへ操作の指示は出ない', pv && pv.execution.nothing_was_set === true && p.spoken.includes('何も設定していない') && commands.length === 0, { pv, spoken: p.spoken, commands });
    const q5 = '調子はどう？';
    queueRounds(q5, [{ chunks: ['いいペースだよ。'] }]);

    const plain = await ask(q5);
    ck('E7 道具の要らない会話は従来どおり（定義を渡さない・往復1回）', plain.calls.length === 1 && plain.calls[0].tools.length === 0 && !plain.body?.toolUse && plain.spoken.includes('いいペース'), { n: plain.calls.length, tools: plain.calls[0]?.tools });
    // ── R-B314-9：自然な言い回し（1周あたり・直近1周・約N周分・実測値の併記・道具未実行・道具の失敗）を捨てない ──
    // 独立計算：仮定2.0L/周 → 8 − 2.0×5.5 ＝ −3.0L、節約 3.0/5.5 ＝ 0.55L/周。現状 8 − 2.4×5.5 ＝ −5.2L。
    const FIXED = /他の考えはある|ライン通過に対して/;
    const natural = async (id, q, rounds, reply) => { const x = await ask(q, rounds);
      ck(id + ' そのまま話す：' + reply, x.spoken.replace(/\s/g, '').includes(reply.replace(/\s/g, '')) && !FIXED.test(x.spoken), { spoken: x.spoken, diag: x.diag.slice(0, 200) }); };
    const scen = (reply, input = { burn_l_per_lap: 2.0 }, name = 'finish_fuel_scenario') => [{ toolUse: [{ name, input }] }, { chunks: [reply] }];
    for (const [id, q, rounds] of [
      ['N1', 'もし燃費を2.0Lに落とせたらゴールまで届く？', scen('燃費2.0Lでも約3.0L足りない推定。1周あたりあと0.55Lの節約が必要。')],
      ['N2', '31番の車のペースはどう？', scen('31番は直近1周が93.0秒。まだ1周分だけだから比較は未確認ね。', { car_number: '31' }, 'rival_pace')],
      ['N3', 'もし燃費を2.0Lに抑えたら足りる？', scen('2.0Lで走っても約3L足りない。約2周分は節約じゃ埋まらないの。')],
      ['N4', 'もし燃費を2.0Lに下げたら届く？', [{ chunks: ['燃費2.0Lでも約3.0L足りない推定。毎周あと0.55Lの節約が必要。'] }]],
      ['N5', '77番の車のペースはどう？', scen('77番はまだ見えていないの。前との差は2.4秒。', { car_number: '77' }, 'rival_pace')],
      ['N6', '仮に燃費を2.0Lにしたらゴールまで足りるかな', scen('今は8.0L、残り6回の通過で約3L足りないよ。毎周0.55Lずつ抑える必要がある。')],
      ['N7', 'もし燃費を2.0Lに抑えられたら何周分足りない？', scen('約1.5周分足りない推定。1周につき0.55Lの節約が要るの。')],
      // 指摘に無い言い回し
      ['N8', 'もし燃費を2.0Lに落とせたら届くかな', scen('残りは5.5周。毎周0.5Lほど抑えても、あと約3リットル足りない計算なの。')],
      ['N9', '燃費を2.0Lにしたら足りる？', [{ chunks: ['いまの実測2.4Lだと約5.2L不足。2.0Lなら約3L不足まで減るよ。'] }]],
    ]) await natural(id, q, rounds, rounds.at(-1).chunks[0]);
    // 検査で止める返答（道具の結果に無い数値）は、道具の結果に基づく短い返答にする。現在値の定型・行き詰まり文にしない。
    const blockedCase = async (id, q, rounds, must, label) => { const x = await ask(q, rounds);
      ck(id + ' ' + label, !x.spoken.includes('7.3') && must.every(m => m.test(x.spoken)) && !FIXED.test(x.spoken), x.spoken); };
    await blockedCase('B1', 'もし燃費を2.0Lに節約したら届く？', scen('燃費2.0Lなら約7.3L残るよ。'), [/2(?:\.0)?L/, /3(?:\.0)?L/, /足りない/], '道具の結果で答え直す（仮定2.0L・約3.0L不足）');
    await blockedCase('B2', 'もし燃費を2.0Lに落としたら間に合う燃料はある？', [{ chunks: ['燃費2.0Lなら約7.3L残るよ。'] }], [/2(?:\.0)?L/, /3(?:\.0)?L/, /足りない/], '道具を呼ばなかった返答も、質問の仮定を計算して答える');
    await blockedCase('B3', '77番の車のラップタイムを教えて', scen('77番は7.3秒速いよ。', { car_number: '77' }, 'rival_pace'), [/77番/, /見え|観測/], '道具の失敗は、分からないことと次の手を返す');
    // ── R-B314-10：呼びかけ・「もしかして」・現在値の質問は、道具へ送らず即答のまま ──
    for (const [i, q] of ['もしかして燃料足りない？', 'もしかしてガス欠？燃料やばい', 'もしもし、燃料どう？', 'もし聞こえてたら燃料教えて', '今の燃費なら足りる？', '燃料のリットル数、今の場合は足りる？', 'かもしれないけど燃料どう？', 'もしもし、このままなら燃料もつ？'].entries()) {
      const x = await ask(q);
      ck('Q' + (i + 1) + ' 現在値の質問は道具にしない（即答・LLM要求0）：' + q, !T.needsTool(q) && x.calls.length === 0 && /fuel_status/.test(x.diag) && x.spoken.length > 0, { need: T.needsTool(q), n: x.calls.length, spoken: x.spoken, diag: x.diag.slice(0, 200) });
    }
    // ── R-B314-11：燃料の回答の直後の仮定の相談（疑問符なし）は、異議にしない ──
    for (const [i, q] of ['もし燃費を2.0Lに落とせたら足りるかな', '仮に燃費を2.0Lにしたらゴールまで足りるかな', '燃料を3L足したら届くかな'].entries()) {
      await ask('燃料足りる？');
      const x = await ask(q, scen('相談' + 'ABC'[i] + 'に答えるね。'));
      ck('D' + (i + 1) + ' 直前の燃料回答の後でも仮定の相談は会話へ：' + q, x.calls.length === 2 && !/取り消す/.test(x.spoken) && x.spoken.includes('に答えるね'), { n: x.calls.length, spoken: x.spoken });
    }

    // 取消：道具の往復中に次の発話が来たら、古い返答を話さない
    const gate = fs.mkdtempSync(path.join(os.tmpdir(), 'b314gate-'));
    queueRounds('もし燃費を1.1Lに落とせたら足りる？燃料', [{ toolUse: [{ name: 'finish_fuel_scenario', input: { burn_l_per_lap: 1.1 } }] }, { chunks: ['古い返答だよ。'], holdGateDir: gate, holdAfterChunk: -1, holdTimeoutMs: 8000 }]);
    await finishAudio(3); const s0 = spoken().length;
    h.w.document.getElementById('chat-input').value = 'もし燃費を1.1Lに落とせたら足りる？燃料'; const first = h.w.sendMsg('typed'); await h.sleep(500);
    h.w.eval('cancelDriverTurn("superseded_urgent")'); await h.sleep(200); fs.writeFileSync(path.join(gate, 'release'), '1'); await Promise.race([first, h.sleep(3000)]); await h.sleep(400); await finishAudio(6);
    ck('E8 往復中に取り消した返答は話さない', !spoken().slice(s0).join('').includes('古い返答'), spoken().slice(s0));
    clearInterval(feed);
    ck('E9 実行中に例外なし・道具の追跡ログ', h.state.errors.length === 0 && logs.join('').includes('[tool_use] {"round":1,"tool":"finish_fuel_scenario","ok":true'), { errors: h.state.errors.slice(0, 3), log: (logs.join('').match(/\[tool_use\].*/g) || []).slice(0, 4) });
  } finally { child.kill('SIGTERM'); }
  console.log('\n=== b314 tool use: ' + pass + ' passed, ' + fail + ' failed ===');
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error('HARNESS_ERROR', e); process.exit(2); });
