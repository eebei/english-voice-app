#!/usr/bin/env node
'use strict';
// B314 Owner削除GO 2026-11-28：LUNAを妨げる旧指示が、実際にLUNAへ送る入力（system＋profile/history＋messages）に無いこと。
//   実renderer → 実server.js(子プロセス・実HTTP) → 実buildSystem → (偽SDK)で、送信直前の system と messages を捕まえて調べる。
//   同じドライバーが直前に官兵衛・James を使った後でも、LUNAへは旧キャラの指示が入らないことを確認する。
//   外部API 0件。実LLMがこの指示でどう答えるかは未検証。
const fs = require('fs'), os = require('os'), path = require('path');
const { spawn } = require('child_process');
const H = require('./tests-fullrenderer-harness.js');
const { buildSystem } = require('./prompts.js');
const ROOT = __dirname;
let pass = 0, fail = 0;
const ck = (n, ok, d) => { (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + n + (ok ? '' : ' -> ' + JSON.stringify(d === undefined ? null : d).slice(0, 900))); ok ? pass++ : fail++; };

// 撤去した旧指示（意味ごと）。1つでもLUNAの入力に残れば不合格。
const OLD = [
  ['一律の運転指導禁止', /運転技術の指導は絶対するな|NEVER coach driving technique/],
  ['診断はドライバー・質問で返す', /診断はドライバーがする|懸念は質問で投げろ|driver diagnoses|raise concerns as questions/i],
  ['欠損を言い切って終える', /来てない」と言い切れ|届いてない」と言|データは無い」と言い切れ|何が無いのかを一言で言って終える|これで終わり。言い訳も約束もしない|say in one line what is missing, and stop|say plainly that (?:you do not have|the value is not)/],
  ['推定の全面禁止', /推測・概算・でっち上げるのは絶対禁止|推測で燃料や周回の数字を作るな|絶対に推測で数字を作るな|Never guess, estimate|Never invent fuel or lap numbers|数値が無ければ作らない/],
  ['範囲の無い1発話1点', /(?<!self-initiated calls, )one transmission = one point/i],
  ['未選択キャラの例', /官兵衛|大松|大石|岡山弁等|Kanbe|Hajime|Oishi|Matthias|Camila|James Mitchell/],
  ['折り返しの約束を含む例', /後で見る」）|I\\?'ll look into it/],
];
// 維持する約束。
const KEEP_JA = [['観測値の捏造禁止', /捏造/], ['折り返しを約束しない', /後で折り返す手段が無い/], ['推定は推定と言う', /推定は推定と明示|推定」であることを添える/]];
const KEEP_EN = [['observed values are not invented', /Never (?:present|turn)[^.]*observed/], ['no callback promise', /no way to come back/], ['estimates are marked', /mark estimates as estimates/]];
const hits = text => OLD.filter(([, re]) => re.test(text)).map(([n, re]) => n + ':' + (text.match(new RegExp('.{0,50}(?:' + re.source + ').{0,30}', re.flags.replace('g', ''))) || [''])[0]);

const live = { lap: 10, fuel: 30, session_type: 'Race', position: 5, fuel_strategy: { avg_fuel_per_lap: 3.7, margin_l: -4, add_fuel_l: 5, pit_required: true } };
for (const character of ['LunaJP', 'Luna']) {
  const bad = [], lost = [];
  for (const mode of ['race', 'strategy', 'debrief', 'default', 'ja-engineering']) for (const [tag, extra] of [['full', { liveData: live, telemetry: 'live' }], ['off', { telemetry: 'off' }], ['empty', { liveData: {}, telemetry: 'bridge' }]]) for (const mc of [240, 35]) {
    const b = buildSystem({ character, mode, max_chars: mc, userName: 'T', ...extra }); const t = String(b.prefix || '') + String(b.suffix || '');
    for (const h of hits(t)) bad.push(mode + '/' + tag + ' ' + h);
    for (const [n, re] of (character === 'LunaJP' ? KEEP_JA : KEEP_EN)) if (!re.test(t)) lost.push(mode + '/' + tag + ' ' + n);
    if (mode === 'race' && !(character === 'LunaJP' ? /【走行中の提案】.*承認と復唱/ : /DRIVING PROPOSALS:.*approval and readback/).test(t)) lost.push(mode + '/' + tag + ' driving proposal');
  }
  ck(character + ' L1 全mode・全データ状態の組み立てに旧指示が無い', bad.length === 0, bad.slice(0, 5));
  ck(character + ' L2 捏造禁止・折り返し禁止・推定の明示・走行中の提案（承認と復唱）は残る', lost.length === 0, lost.slice(0, 5));
}
// 他キャラの定義は削除していない（無差別削除ではない）。
{ const t = c => { const b = buildSystem({ character: c, mode: 'race', max_chars: 240, telemetry: 'off' }); return String(b.prefix) + String(b.suffix || ''); };
  ck('L3 未選択キャラ自身の定義と規則は変えていない（官兵衛・James）', /宇喜多官兵衛/.test(t('Kanbe')) && /診断はドライバーがする/.test(t('Kanbe')) && /James Mitchell/.test(t('James')) && /NEVER coach driving technique/.test(t('James'))); }

async function withServer(fn) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'b314luna-')); const queue = path.join(dir, 'queue'); fs.mkdirSync(queue);
  const capture = path.join(dir, 'system.jsonl'); const port = 31000 + Math.floor(Math.random() * 2000);
  const child = spawn(process.execPath, ['-r', path.join(ROOT, 'tests-wo001-anthropic-stream-stub-preload.js'), 'server.js'], { cwd: ROOT, env: { ...process.env, PORT: String(port), ANTHROPIC_API_KEY: 'sk-test-local-stub', DATABASE_URL: '', JWT_SECRET: '', STRIPE_SECRET_KEY: '', WO019_SDK_QUEUE_DIR: queue, WO014_SYSTEM_CAPTURE_FILE: capture } });
  const logs = []; child.stdout.on('data', d => logs.push(String(d))); child.stderr.on('data', d => logs.push(String(d)));
  await new Promise((res, rej) => { const t = setTimeout(() => rej(new Error('server start timeout')), 20000); child.stdout.on('data', d => { if (String(d).includes('is running')) { clearTimeout(t); res(); } }); child.on('exit', c => rej(new Error('server exit ' + c + logs.join('').slice(-1500)))); });
  let seq = 0;
  const api = { url: 'http://127.0.0.1:' + port,
    queueReply: (forUserText, text) => fs.writeFileSync(path.join(queue, String(++seq).padStart(3, '0') + '-r.json'), JSON.stringify({ forUserText, chunks: [text] })),
    captured: () => (fs.existsSync(capture) ? fs.readFileSync(capture, 'utf8').split('\n').filter(Boolean).map(l => JSON.parse(l)) : []) };
  try { return await fn(api); } finally { child.kill('SIGTERM'); }
}
const lastText = c => String(((c.messages || []).slice(-1)[0] || {}).content || '');
async function finishAudio(h, n = 4) { for (let i = 0; i < n; i++) { await h.sleep(60); for (const a of h.state.audios) { try { a.finish(); } catch (e) {} } } }
const RID = 'sub:90368840';
const ASKS = ['燃料を節約したい。どこで抑える？', '残り周回に燃料は足りそう？', 'ハンドルが重くて曲がりにくい、相談させて', 'それから？', '今のスティントを振り返って'];

(async () => {
  await withServer(async srv => {
    const h = H.boot({ root: ROOT, chatForward: srv.url, localStorage: { pw_auth_user: { id: 'u1' }, pw_auth_token: 'tok-u1' }, user: { id: 'u1', isMember: true, displayName: 'T' } });
    await h.sleep(300);
    h.enterRace({ race: RID, track: 'Sebring International Raceway', car: 'Mercedes-AMG GT3 2020' }); h.set('voiceOn', true);
    let fuel = 40; const send = () => { h.raceSnap({ race: RID, lap: 10, fuel }); h.bridge({ type: 'telemetry_live', lap: 10, fuel, cust_id: 7, session_type: 'Race', session_num: 2, track: 'Sebring International Raceway', car_model: 'Mercedes-AMG GT3 2020', on_track: true, on_pit_road: false, race_instance_id: RID }); };
    send(); const feed = setInterval(() => { fuel -= 0.05; try { send(); } catch (e) {} }, 700);
    const ask = async (text, reply) => { await finishAudio(h, 2); srv.queueReply(text, reply); const before = srv.captured().length; await h.say(text); await h.sleep(500); await finishAudio(h, 6);
      const c = srv.captured().slice(before).find(x => lastText(x) === text) || null;
      const spoken = h.diag(/UTTERANCE_FINAL/).filter(t => /outcome=spoken/.test(t)).slice(-3).map(t => (t.match(/tts_text="([^"]*)"/) || [])[1]).join(' | ');
      return c || { local: true, spoken, route: h.diag(/LOCAL_INTENT_ROUTE/).slice(-1).join('') }; };
    // 直前に別キャラで会話した履歴を作る（旧キャラの口調の返答が残る状態）。
    for (const [eng, q, a] of [['Kanbe', '調子はどうじゃ', 'ぼちぼちじゃ。タイヤを労わるんじゃぞ。'], ['James', 'how is the car', 'Car is fine, mate. Keep it tidy.']]) { h.set('sel', eng); await ask(q, a); }
    for (const eng of ['LunaJP', 'Luna']) {
      // 実際の切り替え：selectEng → セッション開始時に会話を空にする（startSessionと同じ）。保存された記憶は残る。
      h.w.eval('selectEng(' + JSON.stringify(eng) + ');messages=[];'); h.set('selMode', 'race'); await h.sleep(200); await finishAudio(h, 6);
      let sent = 0;
      for (const [i, q] of ASKS.entries()) {
        const c = await ask(q, '応答' + eng + (i + 1) + '。');
        if (c.local) { console.log('   (' + eng + ' R-' + (i + 1) + ' は端末内の回答でLLMへ送らない：' + q + ' → ' + c.spoken + ' ' + c.route.slice(0, 90) + ')');
          ck(eng + ' R-' + (i + 1) + 'L 端末内の回答に、折り返す手段の無い「確認する」の約束が無い', !/計算根拠を確認する|I will confirm the current fuel/.test(c.spoken), c.spoken); continue; }
        sent++;
        const all = c.system + '\n' + JSON.stringify(c.messages);
        ck(eng + ' R-' + (i + 1) + ' 実際の送信（system＋会話）に旧指示と前のキャラの指示が無い：' + q, hits(all).length === 0 && !/ぼちぼちじゃ|Car is fine, mate/.test(all), hits(all).slice(0, 4));
      }
      ck(eng + ' R-N 相談・続き・振り返りがLLMへ届いている', sent >= 3, sent);
    }
    clearInterval(feed);
    ck('R-E 実行中に例外なし', h.state.errors.length === 0, h.state.errors.slice(0, 3));
  });
  console.log('\n=== b314 luna input e2e: ' + pass + ' passed, ' + fail + ' failed ===');
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error('HARNESS_ERROR', e); process.exit(2); });
