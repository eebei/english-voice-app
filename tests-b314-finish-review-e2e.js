#!/usr/bin/env node
'use strict';
// B314 検査 R-B314-7：本人finishの後の燃料の話。
//   実 sendMsg → 実 local-intent-router → 実 callAPI → 実 server.js(子プロセス・実HTTP) → 実 buildSystem → (偽SDK=保存応答) → 実 speak まで通す。
//   定型で答えるのは保存値の事実確認だけ。改善・理由・方法・評価・次の相談は会話（LLM）へ届き、根拠は保存結果。走行中の燃料の値は送らない。
// 代替: Anthropic SDK（保存応答・外部API0件）、TTS/Audio、WebSocket。未検証: 実LLMの回答の意味・実音声・実走。
const fs = require('fs'), os = require('os'), path = require('path');
const { spawn } = require('child_process');
const H = require('./tests-fullrenderer-harness.js');
const ROOT = __dirname;
let pass = 0, fail = 0;
const ck = (n, ok, d) => { (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + n + (ok ? '' : ' -> ' + JSON.stringify(d === undefined ? null : d).slice(0, 900))); ok ? pass++ : fail++; };

async function withServer(fn) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'b314fin-')); const queue = path.join(dir, 'queue'); fs.mkdirSync(queue);
  const capture = path.join(dir, 'system.jsonl');
  const port = 29000 + Math.floor(Math.random() * 2000);
  const child = spawn(process.execPath, ['-r', path.join(ROOT, 'tests-wo001-anthropic-stream-stub-preload.js'), 'server.js'], { cwd: ROOT, env: { ...process.env, PORT: String(port), ANTHROPIC_API_KEY: 'sk-test-local-stub', DATABASE_URL: '', JWT_SECRET: '', STRIPE_SECRET_KEY: '', WO019_SDK_QUEUE_DIR: queue, WO014_SYSTEM_CAPTURE_FILE: capture } });
  const logs = []; child.stdout.on('data', d => logs.push(String(d))); child.stderr.on('data', d => logs.push(String(d)));
  await new Promise((res, rej) => { const t = setTimeout(() => rej(new Error('server start timeout')), 20000); child.stdout.on('data', d => { if (String(d).includes('is running')) { clearTimeout(t); res(); } }); child.on('exit', c => rej(new Error('server exit ' + c + logs.join('').slice(-1500)))); });
  let seq = 0;
  const api = { url: 'http://127.0.0.1:' + port, logs,
    queueReply: (forUserText, text) => fs.writeFileSync(path.join(queue, String(++seq).padStart(3, '0') + '-r.json'), JSON.stringify({ forUserText, chunks: [text] })),
    system: () => (fs.existsSync(capture) ? fs.readFileSync(capture, 'utf8') : '') };
  try { return await fn(api); } finally { child.kill('SIGTERM'); }
}
const finals = h => h.diag(/UTTERANCE_FINAL/).filter(t => /outcome=spoken/.test(t)).map(t => (t.match(/tts_text="([^"]*)"/) || [])[1]);
async function finishAudio(h, n = 4) { for (let i = 0; i < n; i++) { await h.sleep(60); for (const a of h.state.audios) { try { a.finish(); } catch (e) {} } } }
const squash = s => String(s || '').replace(/\s/g, '');
const sentences = s => squash(s).split(/(?<=[。？！])|(?<=[.?!])(?!\d)/).filter(Boolean);
const heard = (spoken, reply) => sentences(reply).every(x => squash(spoken).includes(x));
async function ask(h, text, reply) {
  await finishAudio(h, 2);
  const f0 = finals(h).length, c0 = h.state.chats.length, r0 = h.state.chatResponses.length, l0 = h.diag(/LOCAL_INTENT_ROUTE/).length;
  await h.say(text); await h.sleep(500); await finishAudio(h, 5);
  // 返答の2文目以降は順次再生される（他の発話が先に並ぶことがある）。全文が出るまで再生を進める。
  for (let i = 0; reply && i < 8 && !heard(finals(h).slice(f0).join(''), reply); i++) await finishAudio(h, 4);
  // authority は、この発話を最後に持つ要求の応答だけ（記憶抽出など別の要求と混ぜない）。
  const lastOf = b => String(((b.messages || []).slice(-1)[0] || {}).content || '');
  const chats = h.state.chats.slice(c0), responses = h.state.chatResponses.slice(r0);
  return { text, spoken: finals(h).slice(f0).join(''), chats, others: chats.map(lastOf).filter(x => x !== text).map(x => x.slice(0, 80)), authority: responses.filter((r, i) => chats[i] && lastOf(chats[i]) === text).map(r => r.authority), route: h.diag(/LOCAL_INTENT_ROUTE/).slice(l0).join(' ') };
}

const RID = 'sub:90368840';
// 走行中の値がAIへの指示に残っていないか。値は単位か項目名つきで判定し、時刻（秒の小数が数字に当たる）は除いてから照合する（R-B314-13）。
const LIVE = /(?<![\d.])-?(?:15\.1|14\.4)\s*(?:L(?![A-Za-z])|リットル)|(?:required_fuel|fuel_margin|margin|add_fuel|set_fuel)[a-z_]*\\?"?\s*[=:]\s*\\?"?-?(?:15\.1|14\.4)(?!\d)|calculation_reference_[a-z_]+=|authoritative_laps_to_finish=|current_fuel_l=|残り周回の権威データ待ち|チェッカーまでの自車S\/F通過 \d|】燃料 [\d.]+L/;
const liveLeak = text => (String(text).replace(/\d{4}-\d{2}-\d{2}T[\d:.]+Z?/g, '<time>').match(new RegExp('.{0,60}(?:' + LIVE.source + ').{0,40}')) || [null])[0];
{ const times = 'saved_at 2026-11-29T13:32:14.445Z / evaluation|2026-11-29T21:47:15.157Z|race / "recordedAt":"2026-11-29T23:59:14.400Z" / fuel_at_finish_l=0.68';
  const leaks = ['calculation_reference_required_fuel_to_finish_l=15.1', '必要量は15.1L', 'あと14.4リットル', '"required_fuel_l":15.1', 'fuel_margin_l=-14.4', 'authoritative_laps_to_finish=4', '【現在のライブテレメトリ】燃料 4.5L / 周回 24'];
  ck('R7-X0 値の混入判定：時刻の秒が当たる数字でも不合格にしない', liveLeak(times) === null, liveLeak(times));
  ck('R7-X1 値の混入判定：単位・項目名つきの走行中の値は見つける', leaks.every(l => liveLeak(l) !== null), leaks.filter(l => liveLeak(l) === null)); }
const CONSULT = [
  '今回の燃料戦略、どこを改善すればもっと速くなった？',
  '燃料を節約しながらタイムを落とさない走り方を教えて',
  '給油の量が多すぎたせいで順位を落としたと思う？燃料の話',
  '最後ガス欠しそうで怖かった。次はどうすればいい？',
  '今回のレース、燃料の振り返りして',
  'このレースの燃料どうだった？',
  // 検査 2026-11-29：事実の語を含む相談（289ae2fでは定型になった6問＋英語2問）
  '燃費をもっと良くしたいんだけど手伝って',
  '燃料の消費を抑えたい',
  '余った燃料は無駄だったかな？',
  '残った燃料が多いのは問題？',
  '平均燃費はライバルと比べて高い？',
  '今回の給油量は適切だった？',
  'I want to lower my fuel consumption',
  'Was my fuel average good?',
  // 判定の語に依存しない言い換え（願望・仮定・比較・感想）
  '燃料の話をしよう',
  '給油量はもっと攻められた？',
  '燃料どれくらい残せば安全？',
  '残量0.68Lって攻めた方？',
  '平均燃費を0.1下げたら何が変わる？',
  '燃料はぎりぎりだったよね',
  '次のレースは燃料どれくらい積めばいい？',
  'Could we have added less fuel',
  // 燃料の語が無いゴール後の振り返り（289ae2fでは定型の「計算根拠を確認できない」）
  'ピットは入る必要あった？',
  'あのピットのタイミングは正解だった？',
  '戦略の振り返りをしよう',
  '今回のプランAはどうだった？',
  '後ろとの差が詰まったのはなぜ？',
  '前の車に追いつけなかった理由を一緒に考えて',
  '走りの改善点は？',
  'そのピットの判断、おかしくなかった？',
  '残り周回の読みは合ってた？',
  // 文の後ろ・前だけが事実の問いの形をした相談（一部一致で定型にしない）
  'ライバルの平均燃費は？',
  '次のレースの給油量は？',
  '燃料の残量はどれくらいなら安心できた？',
];
// 実LLMの振り返りは保存値の数字・順位・周・ピットの語を含む。表示と音声がそのまま出ること（走行中の事実の検査で差し替えない・破棄しない）。
const REPLIES = [
  'ゴール時の残量は0.68Lだった。次は3周手前で給油量を決めよう。',
  '11周目のピット、ピットアウト後のペースは良かった。順位はP3を守れた。',
  '現在の記録では23周完了。燃料は36.8L増えて、残り0.68Lだった。',
];
const FACTS = ['ゴールの時、燃料どれくらい残ってた？', '平均の燃費はどれくらいだった？', '給油は何リットルだった？', '残りの燃料は？', '平均燃費は？', '給油量を教えて', '燃料は何リットル残った？', 'How much fuel was left?'];

(async () => {
  await withServer(async srv => {
    for (const mode of ['race', 'debrief']) {
      const h = H.boot({ root: ROOT, chatForward: srv.url, localStorage: { pw_auth_user: { id: 'u1' }, pw_auth_token: 'tok-u1' }, user: { id: 'u1', isMember: true, displayName: 'T' } });
      await h.sleep(300);
      h.enterRace({ race: RID, track: 'Sebring International Raceway', car: 'Mercedes-AMG GT3 2020' }); h.set('voiceOn', true);
      // 走行中の燃料の計算（本人finish直前の不足の値）を、照合番号つきの実際の受信と canonical の計算として届ける。
      const calc = { avg_fuel_per_lap: 3.78, strict_clean_avg_fuel_per_lap: 3.78, strict_clean_laps_sampled: 8, clean_laps_sampled: 8, measured_laps_sampled: 8, fuel_sample_basis: 'pit_excluded_measured',
        required_fuel_l: 15.1, margin_l: -14.4, add_fuel_l: 14.4, estimated_crossings_to_finish: 4, fuel_band: 'critical', pit_required: true };
      const live = fuel => h.live({ lap: 24, fuel, cust_id: 7, session_type: 'Race', track: 'Sebring International Raceway', car_model: 'Mercedes-AMG GT3 2020', on_track: true, on_pit_road: false, position: 5, gap_ahead: 2.4, gap_behind: 1.1, fuel_strategy: calc }, { race: RID, lap: 24, fuel, calc });
      await live(0.68);
      ck(mode + ' R7-0 検査の走行中の値が画面に届いている（空の確認にしない）', h.w.eval('lastTelemetry&&lastTelemetry.fuel_strategy&&lastTelemetry.fuel_strategy.required_fuel_l') === 15.1, h.w.eval('JSON.stringify(lastTelemetry&&lastTelemetry.fuel_strategy)'));
      await h.bridge({ type: 'session_summary', is_race: true, session_type: 'Race', event_type: 'Race', race_instance_id: RID, session_num: 2, cust_id: 7, track: 'Sebring International Raceway', car_model: 'Mercedes-AMG GT3 2020', checker_fuel_l: 0.68, avg_fuel_per_lap: 3.78, strict_clean_avg_fuel_per_lap: 3.78, strict_clean_laps_sampled: 8, completed_laps: 23, total_laps: 23, pit_events: [{ fuel_added_l: 36.83, entry_lap: 11, exit_lap: 12 }] });
      // race＝レース画面のまま（自動の振り返り開始は止める）。debrief＝実際に自動開始する質問票が開いた状態。
      if (mode === 'race') h.set('autoDebriefStarted', true);
      await finishAudio(h, 6); h.set('selMode', mode);
      if (mode === 'debrief') for (let i = 0; i < 40 && !h.w.eval('!!(evidenceDebrief&&evidenceDebrief.active)'); i++) await h.sleep(500);
      ck(mode + ' R7-S 画面の状態が想定どおり', h.w.eval('selMode') === mode && h.w.eval('!!(evidenceDebrief&&evidenceDebrief.active)') === (mode === 'debrief'), { m: h.w.eval('selMode'), d: h.w.eval('!!(evidenceDebrief&&evidenceDebrief.active)') });
      // 実機と同じく、ゴール後も走行中の受信が続く（惰性周回で燃料は減り、レース状態は毎秒更新される）。
      let coast = 5.0;
      await live(coast);
      const feed = setInterval(() => { coast = Math.max(0.2, coast - 0.07); live(coast).catch(() => {}); }, 700);
      for (const [i, q] of CONSULT.entries()) {
        const reply = '相談その' + (i + 1) + '。' + REPLIES[i % REPLIES.length];
        srv.queueReply(q, reply);
        const before = srv.system().length;
        const r = await ask(h, q, reply);
        // 会話の要求だけを見る（振り返り中の記憶抽出 [DRIVER_INSIGHT] は会話ではない）
        const body = r.chats.find(b => String(((b.messages || []).slice(-1)[0] || {}).content || '') === q) || {};
        ck(mode + ' R7-' + (i + 1) + ' 相談は定型にせず会話へ届き、その回答が話される：' + q,
          !!r.chats.find(b => String(((b.messages || []).slice(-1)[0] || {}).content || '') === q) && !/finish_fuel_review/.test(r.route) && !r.authority.includes('deterministic') && heard(r.spoken, reply), { reply, text: r.text, spoken: r.spoken, route: r.route, authority: r.authority, n: r.chats.length, others: r.others });
        for (const o of r.others) console.log('   (other request) ' + o);
        const system = srv.system().slice(before), live = body.liveData || {};
        ck(mode + ' R7-' + (i + 1) + 'b 根拠は保存結果。走行中の燃料の値と入庫の前提は渡さない',
          body.postFinishReview === true && /fuel_at_finish_l=0\.68/.test(body.profileNote || '') && live.fuel_strategy == null && live.strategy_options == null
          && /fuel_at_finish_l=0\.68/.test(system) && !liveLeak(system), { post: body.postFinishReview, live: live.fuel_strategy, hit: liveLeak(system), note: /fuel_at_finish_l=0\.68/.test(system) });
      }
      for (const [i, q] of FACTS.entries()) {
        const r = await ask(h, q);
        ck(mode + ' R7-F' + (i + 1) + ' 保存値の事実確認は定型で即答（LLM要求0）：' + q,
          r.chats.filter(b => String(((b.messages || []).slice(-1)[0] || {}).content || '') === q).length === 0 && /finish_fuel_review/.test(r.route) && /0\.68L/.test(r.spoken) && /3\.78L/.test(r.spoken) && /36\.8L/.test(r.spoken), r);
      }
      const past = await ask(h, '前回のレースの燃料は？');
      ck(mode + ' R7-P 過去レースの質問は今回の保存結果で置き換えない', !/finish_fuel_review/.test(past.route) && !/36\.8L/.test(past.spoken), past);
      ck(mode + ' R7-S2 相談のあいだ画面は切り替わらない', h.w.eval('selMode') === mode, h.w.eval('selMode'));
      if (mode === 'debrief') {
        // 質問票への普通の回答は、従来どおり回答として保存する（会話へ回さない）。
        const before = h.state.chats.length, idx = h.w.eval('evidenceDebrief.index');
        await finishAudio(h, 6); await h.sleep(900); await ask(h, '予定どおりだった');
        ck('debrief R7-G 質問票への回答は回答として記録する', h.w.eval('evidenceDebrief.index') === idx + 1 && !h.state.chats.slice(before).some(b => String(((b.messages || []).slice(-1)[0] || {}).content || '') === '予定どおりだった'), { idx, now: h.w.eval('evidenceDebrief.index') });
      }
      ck(mode + ' R7-E 実行中に例外なし', h.state.errors.length === 0, h.state.errors.slice(0, 3));
      clearInterval(feed);
    }
  });
  console.log('\n=== b314 finish review e2e: ' + pass + ' passed, ' + fail + ' failed ===');
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error('HARNESS_ERROR', e); process.exit(2); });
