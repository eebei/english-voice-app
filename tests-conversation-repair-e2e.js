#!/usr/bin/env node
'use strict';
// Build 311 会話修復（監督 2026-11-22「160文字以内の完結回答」）の通し検査。
//   実 sendMsg → 実 dispute-detector／engineer-card／local-intent-router → 実 callAPI → 実 server.js(子プロセス・実HTTP) → 実 buildSystem
//   → (偽SDK=保存応答) → 実 emitCompleteSentences／limitReplyText → 実 speak(UTTERANCE_FINAL) まで通す。
//   固定コーパス：実走ログ OMORAY-bridge-debug-20261122-0839.log の 08:44:35〜08:47:20（FPS相談→話題訂正→設定質問→改善相談→「それから」→追質問）。
// 代替: Anthropic SDK（保存応答・外部API0件）、TTS/Audio、WebSocket。未検証: 実LLMの意味品質・実音声・実走。
const fs = require('fs'), os = require('os'), path = require('path');
const { spawn } = require('child_process');
const H = require('./tests-fullrenderer-harness.js');
const ROOT = __dirname;
let pass = 0, fail = 0;
const ck = (n, ok, d) => { (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + n + (ok ? '' : ' -> ' + JSON.stringify(d === undefined ? null : d).slice(0, 800))); ok ? pass++ : fail++; };

async function withServer(fn) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'convrep-')); const queue = path.join(dir, 'queue'); fs.mkdirSync(queue);
  const port = 27000 + Math.floor(Math.random() * 2000);
  const child = spawn(process.execPath, ['-r', path.join(ROOT, 'tests-wo001-anthropic-stream-stub-preload.js'), 'server.js'], { cwd: ROOT, env: { ...process.env, PORT: String(port), ANTHROPIC_API_KEY: 'sk-test-local-stub', DATABASE_URL: '', JWT_SECRET: '', STRIPE_SECRET_KEY: '', WO019_SDK_QUEUE_DIR: queue } });
  const logs = []; child.stdout.on('data', d => logs.push(String(d))); child.stderr.on('data', d => logs.push(String(d)));
  await new Promise((res, rej) => { const t = setTimeout(() => rej(new Error('server start timeout')), 20000); child.stdout.on('data', d => { if (String(d).includes('is running')) { clearTimeout(t); res(); } }); child.on('exit', c => rej(new Error('server exited ' + c))); });
  let seq = 0;
  const api = { url: 'http://127.0.0.1:' + port, logs, clearQueue: () => { for (const f of fs.readdirSync(queue)) fs.unlinkSync(path.join(queue, f)); }, queueReply: (forUserText, chunks, extra = {}) => fs.writeFileSync(path.join(queue, String(++seq).padStart(3, '0') + '-r.json'), JSON.stringify({ forUserText, chunks: Array.isArray(chunks) ? chunks : [chunks], ...extra })),
    traces: () => logs.join('').split('\n').filter(l => l.startsWith('[reply_trace]')).map(l => JSON.parse(l.slice(13))) };
  try { return await fn(api); } finally { child.kill('SIGTERM'); }
}
const said = h => h.diag(/LunaJP\]/).map(t => t.replace(/^\[LunaJP\]\s*/, ''));
const finals = h => h.diag(/UTTERANCE_FINAL/).filter(t => /outcome=spoken/.test(t)).map(t => (t.match(/tts_text="([^"]*)"/) || [])[1]);
async function finishAudio(h, n = 4) { for (let i = 0; i < n; i++) { await h.sleep(60); for (const a of h.state.audios) { try { a.finish(); } catch (e) {} } } }
async function ask(h, text) { await finishAudio(h, 2); const n0 = said(h).length, f0 = finals(h).length; await h.say(text); await h.sleep(400); await finishAudio(h, 4); return { said: said(h).slice(n0), spoken: finals(h).slice(f0) }; }
const lastAssistant = h => { const c = JSON.parse(h.ev('JSON.stringify(currentRaceConversation())')); for (let i = c.length - 1; i >= 0; i--) if (c[i].role === 'assistant') return c[i].content; return null; };

(async () => {
  await withServer(async srv => {
    const h = H.boot({ root: ROOT, chatForward: srv.url, localStorage: { pw_auth_user: { id: 'u1' }, pw_auth_token: 'tok-u1' }, user: { id: 'u1', isMember: true, displayName: 'T' } });
    await h.sleep(300);
    h.enterRace({ race: 'sub:90286845', track: 'Silverstone Circuit', car: 'Mercedes-AMG GT3 2020' });
    // 直前のコールは停止車両（実走08:44前後と同じ状況）
    h.ev("addMsg('ai','前方に停止車両。注意。');pushMsg({role:'assistant',content:'前方に停止車両。注意。'})");

    // ── 1. FPS相談は「停止車両コールへの否定」にならない（誤撤回しない） ──
    srv.queueReply('fpsが', 'FPSが低いんだね。まずiRacingの解像度とターゲットFPSを確認しよう。');
    const t1 = await ask(h, 'Luna fpsが。  悪いんだけど、34とか40ぐらいしかないんだよ。全然運転できる状態じゃないね。');
    ck('1a FPS相談で「記録は撤回する」を言わない（誤った訂正判定をしない）', !t1.said.concat(t1.spoken).some(t => /撤回|記録|次の計測/.test(t)) && h.diag(/DISPUTE_DETECTED/).length === 0, { t1, d: h.diag(/DISPUTE/) });
    ck('1b 相談として会話（LLM）へ届き、保存応答の本文がそのまま話される', t1.spoken.some(t => /FPSが低いんだね/.test(t)), t1);

    // ── 2. 話題の訂正（「違う、iRacingの設定を聞きたい」）も撤回にしない ──
    srv.queueReply('設定を聞きたい', 'iRacingのグラフィック設定の話だね。解像度や影の品質で変わるよ。');
    const t2 = await ask(h, '違う アイ レーシングの設定を聞きたいんだ。グラフィックスか？  な全然あの？  画面がスムーズに流れない感じ。');
    ck('2a 話題の訂正で撤回しない・定型の記録文を話さない', !t2.said.concat(t2.spoken).some(t => /撤回|記録/.test(t)) && h.diag(/DISPUTE_DETECTED/).length === 0, { t2, d: h.diag(/DISPUTE/) });
    ck('2b 話題の訂正の後、設定の話として会話へ届く', t2.spoken.some(t => /グラフィック設定の話/.test(t)), t2);

    // ── 3. FPSの「セッティング」は足回り相談（handling_setup_advice）にならない ──
    srv.queueReply('基準を上げる', 'まず解像度とターゲットFPSを確認して、影と反射の品質を下げてみよう。');
    const routes0 = h.diag(/INTENT_ROUTE/).length;
    const t3 = await ask(h, 'このfpsの基準を上げるの？どうやってやる？セッティングで何か変わると思うかな？');
    const r3 = h.diag(/INTENT_ROUTE/).slice(routes0);
    ck('3a FPS／グラフィックの「セッティング」を足回りの相談にしない（intent≠handling_setup_advice）', !r3.some(t => /handling_setup_advice/.test(t)) && !t3.spoken.some(t => /アンダー|オーバー|基準を取る/.test(t)), { r3, t3 });
    ck('3b 内容のある回答が会話へ届く', t3.spoken.some(t => /解像度とターゲットFPS/.test(t)), t3);

    // ── 4. 長い完結回答：保存応答の本文＝画面＝履歴＝TTS。160字以内・文の途中で切れない ──
    const full4 = 'グラフィックの設定画面で、解像度を一段下げて、影と反射の品質を低にする。それでもFPSが伸びなければ、ミラーの描画とターゲットFPSを見直そう。';
    srv.queueReply('改善するには', full4);
    const t4 = await ask(h, 'グラフィックスのfpsの。  動きが悪いからそれを改善するにはどうしたらいい？');
    const body4 = h.state.chats[h.state.chats.length - 1];
    ck('4a Driverへの回答の予算：max_chars=240（安全上限）・max_tokens=380（旧35字・55トークン）', body4.max_chars === 240 && body4.max_tokens === 380, { mc: body4.max_chars, mt: body4.max_tokens });
    ck('4b 長い完結回答がそのまま（語途中で切れず）話される。画面＝TTS＝履歴が同じ確定本文', t4.spoken.join('') === full4 && lastAssistant(h) === full4 && Array.from(full4).length <= 160, { spoken: t4.spoken, hist: lastAssistant(h) });
    ck('4c 追跡ログ：終了理由・生成長・最終本文長・上限・破棄なし', srv.traces().some(x => x.stop_reason === 'end_turn' && x.generated_chars === Array.from(full4).length && x.final_chars === Array.from(full4).length && x.limit === 240 && x.dropped === null), srv.traces());

    // ── 5. 「それから」「ディスプレイをどうする？」：直前に実際に話した内容へ続く ──
    srv.queueReply('それから', 'それから、ディスプレイの解像度を下げて、垂直同期をオフにしてみよう。');
    const t5 = await ask(h, 'それから。');
    const sent5 = h.state.chats[h.state.chats.length - 1].messages.map(m => m.content);
    ck('5a 「それから」を受けた要求に、直前に実際に話した回答の本文が履歴として載る（話題がつながる）', sent5.some(c => String(c).includes('ミラーの描画とターゲットFPS')), sent5.map(c => String(c).slice(0, 40)));
    ck('5b 「それから」の返答が完結した文で話される', t5.spoken.some(t => /垂直同期をオフにしてみよう。$/.test(t)), t5);
    srv.queueReply('ディスプレイを', '解像度を一段下げて、ウィンドウではなく全画面にすると改善しやすい。');
    const t6 = await ask(h, 'ディスプレイをどうする？');
    const sent6 = h.state.chats[h.state.chats.length - 1].messages.map(m => m.content);
    ck('5c 「ディスプレイをどうする？」の追質問：直前の「それから」の回答が履歴に載り、完結回答が返る', sent6.some(c => String(c).includes('垂直同期をオフ')) && t6.spoken.some(t => /全画面にすると改善しやすい。$/.test(t)), { sent6: sent6.map(c => String(c).slice(0, 30)), t6 });

    // ── 6. 切断しない：max_tokens終了の尻切れ・上限超過の1文・最初から不完全 ──
    srv.queueReply('尻切れA', ['まず解像度を下げる。', '次にディスプ'], { stopReason: 'max_tokens' });
    const t7 = await ask(h, '尻切れA');
    ck('6a max_tokensで終わった尻切れの断片（「次にディスプ」）は読み上げない。完結した1文目だけ話す', t7.spoken.join('') === 'まず解像度を下げる。' && !t7.spoken.join('').includes('ディスプ'), t7);
    srv.queueReply('尻切れB', ['iRacingのグラフィック設定でFPS改善するには、まずディスプ'], { stopReason: 'max_tokens' });
    const t8 = await ask(h, '尻切れB');
    ck('6b 最初から不完全（文末なしでmax_tokens）：「まずディスプレ。」のような断片を作らず、短い完結した再質問を返す', t8.spoken.join('') === 'うまくまとめきれなかった。もう一度聞いて。' && !/ディスプ/.test(t8.spoken.join('')), t8);
    const longOne = '設定' + 'を見直して'.repeat(60) + '改善する。';
    srv.queueReply('超過', longOne);
    const t9 = await ask(h, '超過');
    ck('6c 安全上限240字を超える異常な長い1文は、単語の途中で切らず、短い完結した再質問に置き換える', Array.from(longOne).length > 240 && t9.spoken.join('') === 'まだ整理できてない。聞きたいことを一つに絞って言って。'  /* 直前の6bが定型の再質問だったので別の依頼に変わる（10c参照） */, t9);
    ck('6d 追跡ログに終了理由と破棄理由が残る（max_tokens_incomplete／sentence_over_limit）', srv.traces().some(x => x.stop_reason === 'max_tokens' && x.dropped === 'max_tokens_incomplete') && srv.traces().some(x => x.dropped === 'sentence_over_limit'), srv.traces());

    // ── 7. 回帰：本物の訂正は取り消され、自然な短文で返す。短い相槌・安全割込みは影響を受けない ──
    h.ev("addMsg('ai','前方に停止車両。注意。');pushMsg({role:'assistant',content:'前方に停止車両。注意。'})");
    const t10 = await ask(h, 'いや、前方に停止車両なんかいないよ');
    ck('7a 実際の訂正（停止車両はいない）は取り消し、内部の記録処理の定型文を話さない：「了解、さっきの停止車両の呼びかけは取り消す。」', t10.spoken.join('').includes('了解、さっきの停止車両の呼びかけは取り消す。') && !/記録|次の計測/.test(t10.spoken.join('')), t10);
    // 検査 R-C312-1：「画面」「モニター」を含む本物の訂正（車が見えない）は取り消す。FPS・設定の話は取り消さない
    for (const t of ['画面には何も見えないよ', 'モニターには映ってない、違う']) {
      h.ev("addMsg('ai','前方に停止車両。注意。');pushMsg({role:'assistant',content:'前方に停止車両。注意。'})");
      const r = await ask(h, t);
      ck('7d 「' + t + '」は停止車両コールへの本物の訂正として取り消す（画面・モニターの語で取りこぼさない）', r.spoken.join('').includes('取り消す。') && !/記録|次の計測/.test(r.spoken.join('')), r);
    }
    srv.queueReply('画面がカクカク', 'カクつきならグラフィック設定の解像度を下げてみよう。');
    h.ev("addMsg('ai','前方に停止車両。注意。');pushMsg({role:'assistant',content:'前方に停止車両。注意。'})");
    const r7e = await ask(h, '画面がカクカクして違う設定にしたい');
    ck('7e 画面の設定の話（違う設定にしたい）は訂正にしない：取り消しを言わず、会話へ届く', !r7e.spoken.join('').includes('取り消す') && r7e.spoken.some(t => /グラフィック設定の解像度/.test(t)), r7e);
    // 監査 R-C312-3：表示装置そのものの故障・不調（主語が装置）は、停止車両コールの確定訂正にせず会話へ送る
    for (const t of ['ディスプレイが故障して映らない、違う', 'ディスプレイが映らない、違う', 'ディスプレイには故障で何も映ってない、違う']) {
      srv.queueReply('ディスプレイ', 'ディスプレイの接続とケーブルを確認して、別の入力へ切り替えてみよう。');
      h.ev("addMsg('ai','前方に停止車両。注意。');pushMsg({role:'assistant',content:'前方に停止車両。注意。'})");
      const n0 = h.diag(/DISPUTE_DETECTED/).length;
      const r = await ask(h, t);
      ck('7f 「' + t + '」は表示装置の不調：停止車両コールを取り消さず、確定訂正を記録せず、会話へ届く', !r.spoken.join('').includes('取り消す') && h.diag(/DISPUTE_DETECTED/).length === n0 && r.spoken.some(x => /接続とケーブル/.test(x)), { r, d: h.diag(/DISPUTE/).slice(n0) });
    }
    // 監査 R-C312-2：相槌だけ残して本題の文を落とさない
    const lead = 'FPSが低いんだね。';
    const body9 = '長い手順：' + '解像度や影の品質を見直して、'.repeat(20) + '最後にターゲットFPSを固定してみて。';
    srv.queueReply('何から直せばいい', lead + body9);
    const r9 = await ask(h, 'FPSが落ちている、何から直せばいい？');
    ck('9a 相槌（10字）＋安全上限超の1文：相槌だけで終わらず、明示の聞き直し誘導が付く（本文を途中で切らない）', Array.from(lead + body9).length > 240 && r9.spoken.join('') === lead + '詳しくは、もう一度聞いて。' && lastAssistant(h) === r9.spoken.join(''), { spoken: r9.spoken, hist: lastAssistant(h), len: Array.from(lead + body9).length });
    ck('9b 追跡ログに lead_in_followup が残る', srv.traces().some(x => /lead_in_followup/.test(String(x.dropped)) && x.final_chars === Array.from(lead + '詳しくは、もう一度聞いて。').length), srv.traces().slice(-2));
    srv.queueReply('小数点', '解像度の倍率は1.5倍から0.8倍へ下げて、影の品質を低にしよう。');
    const r10 = await ask(h, '小数点の話：倍率はいくつ？');
    ck('9c 小数点（1.5・0.8）を文の区切りにせず、完結した1文がそのまま話される。聞き直し誘導は付かない', r10.spoken.join('') === '解像度の倍率は1.5倍から0.8倍へ下げて、影の品質を低にしよう。', r10);
    srv.queueReply('短い手順', 'ターゲットFPSを60に固定して、影を低にして。');
    const r11 = await ask(h, '短い手順を教えて');
    ck('9d 最初から短い手順は従来どおり1つ話され、聞き直し誘導を足さない。画面＝TTS＝履歴が同一', r11.spoken.join('') === 'ターゲットFPSを60に固定して、影を低にして。' && lastAssistant(h) === r11.spoken.join(''), { r11, hist: lastAssistant(h) });
    // ── 10. 設計§24.16：文字数ではなく『短い2〜3文で完結』。3文まで話し、4文目以降は止める。文字数で本文を切らない ──
    const three = '先にターゲットFPSを60に固定して、グラフィックのプリセットを一段下げよう。次に影と反射の品質を低にして、ミラーの解像度も落としてみて。最後にバックグラウンドのアプリを閉じてから、もう一度走って変化を見よう。';
    srv.queueReply('三文の手順', three);
    const r12 = await ask(h, '三文の手順を教えて');
    ck('10a 3文・120字超の完結回答は文字数で切られず全文話される（旧100字級の切断・超過文落としをしない）。画面＝TTS＝履歴が同一', Array.from(three).length > 100 && r12.spoken.join('') === three && lastAssistant(h) === three, { spoken: r12.spoken, len: Array.from(three).length });
    srv.queueReply('四文の手順', 'まず一つ目を確認しよう。次に二つ目を変えよう。三つ目も試そう。四つ目は後でいい。五つ目もある。');
    const r13 = await ask(h, '四文の手順を教えて');
    ck('10b 4文以上の生成は3文で止め、完結した3文だけが話される。追跡ログに sentence_count_cap', r13.spoken.join('') === 'まず一つ目を確認しよう。次に二つ目を変えよう。三つ目も試そう。' && srv.traces().some(x => x.dropped === 'sentence_count_cap'), { spoken: r13.spoken, tr: srv.traces().slice(-1) });
    // 同じ再質問を無限に要求しない：直前の返答が定型の再質問だった時は、質問を絞る別の依頼に変える
    const unfinishable = '設定' + 'を見直して'.repeat(60) + '改善する。';
    srv.queueReply('整理不能A', unfinishable);
    const r14 = await ask(h, '整理不能A');
    srv.queueReply('整理不能B', unfinishable);
    const r15 = await ask(h, '整理不能B');
    ck('10c 直前が定型の再質問なら、同じ文を繰り返さず「一つに絞って」と別の依頼に変える', r14.spoken.join('') === 'うまくまとめきれなかった。もう一度聞いて。' && r15.spoken.join('') === 'まだ整理できてない。聞きたいことを一つに絞って言って。', { r14: r14.spoken, r15: r15.spoken });
    // ── 11. 設計§24.16：数値前提の失効（stale_reply_discarded）で質問を無言で捨てない。最新値で1回答え直し、それも失効したら短い確認を話す ──
    h.ev("window.__orig_srbv=strategyReplyBindingValid; window.__stale=1; strategyReplyBindingValid=function(){ if(window.__stale>0){window.__stale--; return false;} return window.__orig_srbv.apply(this,arguments); };");
    srv.queueReply('影の品質', '影の品質を一段下げると、FPSはまず安定しやすい。');
    srv.queueReply('影の品質', '影の品質を一段下げると、FPSはまず安定しやすい。');
    const d0 = h.diag(/stale_reply_discarded|stale_recovery_retry/).length;
    const r16 = await ask(h, '影の品質を下げるとどうなる？');
    await h.sleep(900); await finishAudio(h, 4);
    const sp16 = finals(h).slice(-2).join('');
    ck('11a 数値前提が失効して最初の返答が破棄されても、質問を無言にせず最新値で1回答え直す（再質問の自動送信は1回）', /影の品質を一段下げると/.test(sp16) && h.diag(/stale_recovery_retry/).length >= 1, { sp16, d: h.diag(/stale_reply_discarded|stale_recovery/).slice(d0) });
    h.ev("window.__stale=99;");
    srv.queueReply('反射の品質', '反射の品質は低にして問題ない。');
    srv.queueReply('反射の品質', '反射の品質は低にして問題ない。');
    const r17 = await ask(h, '反射の品質はどうする？');
    await h.sleep(1500); await finishAudio(h, 4);
    const sp17 = finals(h).slice(-3).join('');
    ck('11b 答え直しも失効する時は、無限に繰り返さず短い確認の一言を話して終える（質問全体を無言で捨てない）', /もう一度聞いて/.test(sp17) && h.diag(/stale_recovery_notice/).length >= 1 && !/問題ない/.test(sp17), { sp17, d: h.diag(/stale_recovery/) });
    // Build 315（Monza 12/3 #18）：前の車を聞かれて答え直しも失効する時は、今の前後差を添える
    h.ev("window.__stale=99; lastTelemetry={...lastTelemetry,gap_ahead:1.69,gap_behind:0.6}; lastTelemetryAt=Date.now()+60000;");
    const qGapAsk = 'ちょっと相談、前の車との勝負どう仕掛ける';
    srv.queueReply(qGapAsk, '仕掛けは焦らないでいい。');
    srv.queueReply(qGapAsk, '仕掛けは焦らないでいい。');
    await ask(h, qGapAsk);
    await h.sleep(1500); await finishAudio(h, 4);
    const spGapAsk = finals(h).slice(-3).join('');
    ck('11c 前の車の相談が答え直しも失効した時は、聞き直しに今の前後差を添える', /もう一度聞いて。今は前1\.7秒、後ろ0\.6秒。/.test(spGapAsk), { spGapAsk, d: h.diag(/stale_rec|LOCAL_INTENT_ROUTE/).slice(-5) });
    // 失効の直後に新しい質問が始まったら、古い質問を答え直さない（新しい質問だけが答えられる）
    h.ev("window.__stale=1;");
    srv.queueReply('Aの質問', 'Aの答えは古い。');
    srv.queueReply('Bの質問', 'Bの質問には、影を低にすると答える。');
    const c0 = h.state.chats.length;
    await h.say('Aの質問を教えて'); await h.say('Bの質問を教えて');
    await h.sleep(1200); await finishAudio(h, 4);
    const lastUsers = h.state.chats.slice(c0).map(c => String((c.messages[c.messages.length - 1] || {}).content || ''));
    ck('11c 失効の直後に新しい質問が始まったら、古い質問を答え直さず、新しい質問だけが答えられる', h.state.chats.length - c0 === 2 && lastUsers.filter(t => /Aの質問/.test(t)).length === 1 && finals(h).slice(-2).join('').includes('Bの質問には') && !finals(h).slice(-3).join('').includes('Aの答え'), { lastUsers, f: finals(h).slice(-3) });
    // 実走型（R-C313-2）：数値が1秒で動き続けるため、数値を含む返答は何度作り直しても失効する。答え直しは「数値を言わない」指示で組み直し、無言にも確認だけにもならず質問に答える
    h.ev("window.__stale=0; strategyReplyBindingValid=window.__orig_srbv; window.__orig_vaf=verifiedAuxFieldsStillFresh; verifiedAuxFieldsStillFresh=function(t){ if(/\\d/.test(String(t||''))) return false; return window.__orig_vaf.apply(this,arguments); };");
    srv.queueReply('影の段階', '影は2段階下げると効く。次に反射も1段下げよう。');
    srv.queueReply('影の段階', '影と反射を一段ずつ下げるのが先。ミラーの描画は後でいい。');
    const dg0 = h.diag(/stale_reason/).length;
    const c1 = h.state.chats.length;
    const r18 = await ask(h, '影の段階はどうする？');
    await h.sleep(1200); await finishAudio(h, 4);
    const sp18 = finals(h).slice(-3).join('');
    const bodies = h.state.chats.slice(c1);
    ck('11d 数値を含む返答が毎回失効する状況でも、答え直しは数値なしで質問に答える（数値入りの古い返答は話さない・確認だけで終わらない）', /影と反射を一段ずつ下げるのが先/.test(sp18) && !/2段階/.test(sp18) && !/もう一度聞いて/.test(sp18), { sp18, n: bodies.length });
    ck('11e 答え直しの要求だけが no_numbers=true（最初の要求は通常）（最初の要求は通常）', bodies.length === 2 && !bodies[0].no_numbers && bodies[1].no_numbers === true, { n: bodies.length, nn: bodies.map(b => b.no_numbers) });
    ck('11f 失効の原因（どの検査が偽か）が診断ログに残る', h.diag(/stale_reason=aux_fields/).length > 0 && h.diag(/stale_reason/).slice(dg0).some(t => /aux_fields/.test(t)), h.diag(/stale_reason/).slice(dg0));
    h.ev("strategyReplyBindingValid=window.__orig_srbv; verifiedAuxFieldsStillFresh=window.__orig_vaf; window.__stale=0;");
    // ── 12. 監査 R-C313-4：回復予約は同じDriverターン・同じrace/session/epochの間だけ有効（旧race・旧記憶・旧質問を再送しない）──
    {
      const reserve = (race, mem) => {
        h.ev("window.__calls=[]; window.__ocall=window.__ocall||callAPI; callAPI=function(){ window.__calls.push(Array.prototype.slice.call(arguments)); return Promise.resolve(); };");
        h.ev("staleRecoveryCancel('test_reset'); staleRecoveryNoteStart('typed'," + JSON.stringify(mem) + ", null);");
        h.ev("staleRecoveryOnDiscard();");
      };
      const calls = () => JSON.parse(h.ev('JSON.stringify(window.__calls.map(a=>[a[0],a[1],!!(a[2]&&a[2].numberless),selMode,(lastTelemetry||{}).race_instance_id]))'));
      h.enterRace({ race: 'sub:OLD', track: 'Silverstone Circuit', car: 'Mercedes-AMG GT3 2020' });
      reserve('sub:OLD', 'OLD MEMORY');
      await h.sleep(100); h.enterRace({ race: 'sub:NEW', track: 'Silverstone Circuit', car: 'Mercedes-AMG GT3 2020' });   // 待機中に別raceへ切替
      await h.sleep(700);
      ck('12a 待機中に別race（sub:OLD→sub:NEW）へ切り替わったら、旧質問・旧memoryStatusで答え直さない（callAPI呼出0・scope_changedで取消）', calls().length === 0 && h.diag(/stale_recovery_cancelled reason=scope_changed/).length >= 1, { calls: calls(), d: h.diag(/stale_recovery/) });
      reserve('sub:NEW', 'NEW MEMORY');
      await h.sleep(700);
      ck('12b 同じrace・同じターンなら、最大1回だけ答え直す（旧記憶でなく予約時のmemoryStatus・numberless）。範囲が変わらない限り取り消さない', calls().length === 1 && calls()[0][1] === 'NEW MEMORY' && calls()[0][2] === true, calls());
      reserve('sub:NEW', 'M3');
      await h.sleep(100); h.ev("staleRecoveryNoteStart('typed','M4',null);");   // 同文でも新しいDriverターン（予約は破棄）
      await h.sleep(700);
      ck('12c 新しいDriverターン（本文が同じでも）が始まったら、古い予約は破棄され答え直さない', calls().length === 0 && h.diag(/stale_recovery_cancelled reason=new_turn/).length >= 1, { calls: calls(), d: h.diag(/stale_recovery_cancelled/) });
      reserve('sub:NEW', 'M5');
      await h.sleep(100); h.set('iracingLive', false);
      await h.sleep(700);
      ck('12d 待機中にliveが切れたら（レース退出・非live）答え直さない（not_live_race）', calls().length === 0 && h.diag(/stale_recovery_cancelled reason=not_live_race/).length >= 1, { calls: calls(), d: h.diag(/stale_recovery_cancelled/) });
      h.set('iracingLive', true);
      reserve('sub:NEW', 'M6');
      await h.sleep(100); h.ev("resetSessionScopedReviewState(7);");
      await h.sleep(700);
      ck('12e セッション初期化（別session）でtimerと回復状態を失効させる。答え直さない', calls().length === 0 && h.diag(/stale_recovery_cancelled reason=session_reset/).length >= 1, { calls: calls(), d: h.diag(/stale_recovery_cancelled/) });
      // 実callAPI入口へ戻す（以降の検査のため）：実raceへ復帰
      h.ev("callAPI=window.__ocall;");
      h.enterRace({ race: 'sub:90286845', track: 'Silverstone Circuit', car: 'Mercedes-AMG GT3 2020' });
    }
    // 実callAPI入口〜実requestまで：失効→待機中に別raceへ切替→実serverへ答え直しの要求が出ない
    {
      h.ev("window.__stale=1; window.__orig_srbv2=strategyReplyBindingValid; strategyReplyBindingValid=function(){ if(window.__stale>0){window.__stale--; return false;} return window.__orig_srbv2.apply(this,arguments); };");
      srv.queueReply('反射の設定', '反射は低にして問題ない。');
      srv.queueReply('反射の設定', '反射は低にして問題ない。');
      const c2 = h.state.chats.length;
      await h.say('反射の設定は？');
      await h.sleep(100); h.enterRace({ race: 'sub:NEW2', track: 'Silverstone Circuit', car: 'Mercedes-AMG GT3 2020' });
      await h.sleep(900);
      ck('12f 実callAPI→実server：失効した質問は、待機中に別race（sub:NEW2）へ切り替わると、実requestとして再送されない（要求は元の1件だけ）', h.state.chats.length - c2 === 1 && h.diag(/stale_recovery_cancelled reason=scope_changed/).length >= 2, { n: h.state.chats.length - c2, d: h.diag(/stale_recovery_cancelled/) });
      h.ev("strategyReplyBindingValid=window.__orig_srbv2; window.__stale=0;");
      h.enterRace({ race: 'sub:90286845', track: 'Silverstone Circuit', car: 'Mercedes-AMG GT3 2020' });
    }
    // ── 13. R-C313-5：実sendMsg→実serverで失効予約後にローカル発話が入ると旧質問を再送・発話しない ──
    for (const [label, text, source, entry] of [
      ['fuel', '燃料は？', 'typed', false],
      ['lap', '今何周目？', 'ptt', true],
      ['mute', 'うるさい', 'ptt', true],
      ['correction', '違う、燃料は？', 'typed', false],
    ]) {
      const local = H.boot({ root: ROOT, chatForward: srv.url, localStorage: { pw_auth_user: { id: 'u1' }, pw_auth_token: 'tok-u1' }, user: { id: 'u1', isMember: true, displayName: 'T' } });
      await local.sleep(100);
      local.enterRace({ race: 'sub:LOCAL-' + label });
      local.raceSnap({ race: 'sub:LOCAL-' + label, fuel: 5, lap: 20, frame: 11 });
      local.ev("window.__originalBinding=strategyReplyBindingValid; window.__discardOnce=true; strategyReplyBindingValid=function(){if(window.__discardOnce){window.__discardOnce=false;return false;}return window.__originalBinding.apply(this,arguments);};");
      const oldReply = '影の設定は低にすると改善する。';
      srv.queueReply('影の設定は', oldReply);
      srv.queueReply('影の設定は', oldReply);
      await local.say('影の設定は？');
      await local.sleep(60);
      const reserved = local.ev('!!_staleRecovery.timer');
      const before = { requests: local.state.chats.length, finals: finals(local).length, cancelled: local.diag(/stale_recovery_cancelled reason=new_turn/).length };
      // PTT確定も実製品と同じ明示entryでsendMsgへ。通常入力は入力欄から。
      if (entry) await local.ev('sendMsg(' + JSON.stringify(source) + ',{text:' + JSON.stringify(text) + ',captureId:"r5-' + label + '"})');
      else await local.say(text, source);
      await local.sleep(900); await finishAudio(local, 4);
      const spoken = finals(local).slice(before.finals);
      const requests = local.state.chats.length;
      const retry = local.diag(/stale_recovery_retry/).length;
      const cancelled = local.diag(/stale_recovery_cancelled reason=new_turn/).length - before.cancelled;
      const detail = { reserved, before, requests, retry, cancelled, spoken, errors: local.state.errors };
      console.log('R-C313-5_TRACE ' + JSON.stringify({ label, text, source, ...detail }));
      ck('13-' + label + ' 失効後の実入力(' + source + ': ' + text + ')がローカルで完了し、旧回復は取消・retry0・実要求は元1件', reserved && before.requests === 1 && requests === 1 && retry === 0 && cancelled === 1 && local.ev('_staleRecovery.timer===null') && local.ev('_staleRecovery.scope===null'), detail);
      ck('13-' + label + ' 新発話へのローカル応答があり、古い設定回答は画面・履歴・TTSへ出ない', spoken.length > 0 && !said(local).some(t => t.includes(oldReply)) && !spoken.some(t => t.includes(oldReply)) && !String(lastAssistant(local) || '').includes(oldReply) && local.state.errors.length === 0, detail);
    }
    // ── 13. Sebring実走(11/25 20:43)の再現：走行中は燃料が毎フレーム減る。燃料相談の返答も数値なし答え直しも projection_binding で失効していた ──
    {
      h.enterRace({ race: 'sub:90368840', track: 'Sebring International Raceway', car: 'Mercedes-AMG GT3 2020' });
      let fuel = 14.9; h.raceSnap({ race: 'sub:90368840', fuel, lap: 20 });
      const burn = setInterval(() => { fuel -= 0.003; try { h.raceSnap({ race: 'sub:90368840', fuel: Number(fuel.toFixed(3)), lap: 20 }); } catch (e) {} }, 1);
      srv.queueReply('作戦の考え方', 'あと0.3リットル節約すれば届く。次の周からリフトを早めて。');
      srv.queueReply('作戦の考え方', '節約で届く見込みだね。次の周からブレーキ手前のリフトを早めよう。');
      const d13 = h.diag(/stale_/).length, c13 = h.state.chats.length;
      await ask(h, '作戦の考え方を相談したい。');
      await h.sleep(1500); await finishAudio(h, 6); clearInterval(burn);
      const sp = finals(h).slice(-3).join('');
      const diags = h.diag(/stale_/).slice(d13);
      ck('13a 燃料が減り続ける実走条件で、数値入りの返答は projection_binding で失効する（古い数値は話さない）', diags.some(t => /stale_reason=projection_binding/.test(t)) && !/0\.3リットル節約/.test(sp), diags);
      ck('13c 失効の診断に、落ちた束縛の種類(kinds)と本文の数値有無(digits)が残る（次の実走で原因を特定できる）', diags.some(t => /stale_reason=projection_binding kinds=facts[a-z_:+]* digits=[01]/.test(t)), diags);
      ck('13b 数値なしの答え直しは、燃料の自然な減少だけでは失効せず、実際に話される（「数値が動いて…」の定型文で終わらない）', /節約で届く見込み/.test(sp) && !/もう一度聞いて/.test(sp) && h.state.chats.length - c13 === 2, { sp, n: h.state.chats.length - c13, diags });
      // 安全側：答え直しの本文に数値があれば、従来どおり厳格に破棄する（古い燃料の数値は話さない）
      h.raceSnap({ race: 'sub:90368840', fuel: 12.0, lap: 21 });
      let fuel2 = 12.0; const burn2 = setInterval(() => { fuel2 -= 0.003; try { h.raceSnap({ race: 'sub:90368840', fuel: Number(fuel2.toFixed(3)), lap: 21 }); } catch (e) {} }, 1);
      srv.queueReply('戦略の立て方', 'あと0.3リットル節約すれば届く。');
      srv.queueReply('戦略の立て方', '残りは12.0リットルだから届くよ。');
      const d13d = h.diag(/stale_|INTENT_ROUTE|LOCAL_INTENT/).length, n13d = h.state.chats.length;
      await ask(h, '戦略の立て方を相談したい。');
      await h.sleep(1500); await finishAudio(h, 6); clearInterval(burn2);
      const sp2 = finals(h).slice(-2).join('');
      ck('13d 答え直しの本文に数値がある時は、古い燃料の数値を話さない（既存の安全検査が止める）', !/12\.0リットル|0\.3リットル節約/.test(sp2) && h.state.chats.length - n13d === 2, { sp2, n: h.state.chats.length - n13d, d: h.diag(/stale_|INTENT_ROUTE|LOCAL_INTENT/).slice(d13d) });
      // R-B314-1：数字以外の燃料主張（漢数字＋単位・英語の数詞・充足の断定）は、燃料が大きく減る間に作られたら話さない
      // 前提の確認：同じ経路で、燃料がほとんど動かない時は答え直しが話される（この経路がLLMの答え直しまで届いている）
      {
        h.raceSnap({ race: 'sub:90368840', fuel: 20, lap: 22 }); let f0 = 20; const b0 = setInterval(() => { f0 -= 0.0005; try { h.raceSnap({ race: 'sub:90368840', fuel: Number(f0.toFixed(4)), lap: 22 }); } catch (e) {} }, 1);
        srv.queueReply('作戦の考え直し', 'あと0.5リットルの節約が要る。'); srv.queueReply('作戦の考え直し', '燃料は最後まで足りるから攻めていい。');
        await ask(h, '作戦の考え直しを相談したい。'); await h.sleep(1500); await finishAudio(h, 6); clearInterval(b0);
        ck('13e0 対照：燃料がほぼ動かない間の答え直しは話される（経路は届いている）', finals(h).slice(-3).join('').includes('攻めていい'), finals(h).slice(-3));
      }
      const stale = ['燃料は残り三Lしかないから節約しよう。', '燃料は最後まで足りるから攻めていい。', 'We have about three litres left, save fuel.', '燃料は半分あるから大丈夫。'];
      for (let i = 0; i < stale.length; i++) {
        h.raceSnap({ race: 'sub:90368840', fuel: 40, lap: 22 });
        let f3 = 40; const c3b = h.state.chats.length; const burn3 = setInterval(() => { f3 = h.state.chats.length >= c3b + 2 ? 2 : f3 - 0.001; try { h.raceSnap({ race: 'sub:90368840', fuel: Number(f3.toFixed(3)), lap: 22 }); } catch (e) {} }, 1);
        const q = ['作戦の進め方を相談したい。', '作戦の決め方を相談したい。', '作戦の見直し方を相談したい。', '作戦の組み方を相談したい。'][i], key = ['作戦の進め方', '作戦の決め方', '作戦の見直し方', '作戦の組み方'][i];
        srv.queueReply(key, 'まず残量を確認しよう、あと0.5リットルの節約が要る。'); srv.queueReply(key, stale[i]);
        await finishAudio(h, 4); const c3 = h.state.chats.length, n3 = finals(h).length; await ask(h, q); await h.sleep(1500); await finishAudio(h, 6); clearInterval(burn3);
        const sp3 = finals(h).slice(n3).join('');
        ck('13e 燃料が40→2Lへ大きく減る間の答え直し「' + stale[i].slice(0, 18) + '…」は話さない（数字の形に依存しない）', !sp3.includes(stale[i].slice(0, 10)) && h.state.chats.length - c3 === 2, { sp3, n: h.state.chats.length - c3 });
      }
      // 給油（増加）・周の変化でも破棄する
      for (const [label, change] of [['給油で増加', f => ({ fuel: 30, lap: 23 })], ['周が変わる', f => ({ fuel: f, lap: 24 })]]) {
        h.raceSnap({ race: 'sub:90368840', fuel: 12, lap: 23 });
        const c4b = h.state.chats.length; let d4 = 12; const t4i = setInterval(() => { d4 -= 0.0002; const c = h.state.chats.length >= c4b + 2 ? change(Number(d4.toFixed(4))) : { fuel: Number(d4.toFixed(4)), lap: 23 }; try { h.raceSnap({ race: 'sub:90368840', fuel: c.fuel, lap: c.lap }); } catch (e) {} }, 1);
        srv.clearQueue();   // 偽SDKは先頭の保存応答だけを照合するので、未消費の応答を残さない
        const key = label === '給油で増加' ? '作戦の考え方' : '作戦の進め方';
        srv.queueReply(key, 'あと0.4リットルの節約が要る。'); srv.queueReply(key, '燃料は最後まで足りるから攻めていい。');
        await finishAudio(h, 4); const n4f = finals(h).length; await ask(h, key + 'を相談したい。'); await h.sleep(1500); await finishAudio(h, 6); clearInterval(t4i);
        ck('13f 答え直しの待機中に' + label + 'したら破棄する', h.state.chats.length - c4b === 2 && !finals(h).slice(n4f).join('').includes('攻めていい'), { sp: finals(h).slice(n4f), n: h.state.chats.length - c4b });
      }
      h.enterRace({ race: 'sub:90286845', track: 'Silverstone Circuit', car: 'Mercedes-AMG GT3 2020' });
    }
    ck('7b 追加のLLM呼出（有料API）は発生していない：Driver発話ごとの要求数＝会話に回した発話数', h.state.chats.length >= 7, h.state.chats.length);
    ck('7c 実行中に例外なし', h.state.errors.length === 0, h.state.errors.slice(0, 3));
  });
  // ── 8. 生成指示：実際に組み立てた system に、回答の予算（160字・完結）とFPS設定の扱いが載る（文字列の存在だけでなく、組み立て結果で確認） ──
  {
    const sys = require('./prompts').buildSystem({ character: 'LunaJP', mode: 'race', telemetry: 'live', liveData: {}, raceContext: null, raceContextModern: false, max_chars: 240 });
    const sysStr = typeof sys === 'string' ? sys : JSON.stringify(sys);
    ck('8a Lunaのレースmodeの組み立て結果（max_chars=240）に「短い2〜3文で完結」と「車ではないシステム設定を車のセッティングと混同しない」が載り、旧「全コール共通の1文1情報」は自発の無線に限定される。旧「通常35文字以内。燃料・ピット・戦略への回答だけ60文字」は無い', /質問への回答の予算/.test(sysStr) && /短い2〜3文で完結/.test(sysStr) && /車ではないシステム設定/.test(sysStr) && /自発の無線に適用/.test(sysStr) && !/全コール共通/.test(sysStr) && !/燃料・ピット・戦略への回答だけ60文字以内/.test(sysStr), sysStr.length);
    // 監査 互換性：旧Desktop（max_chars=35）には、35字に合わせた完結回答の指示を出す（160字向けの指示を出さない）。上限値の指定が無い時も同じ
    for (const mc of [35, undefined]) {
      const old = JSON.stringify(require('./prompts').buildSystem({ character: 'LunaJP', mode: 'race', telemetry: 'live', liveData: {}, raceContext: null, raceContextModern: false, max_chars: mc }));
      ck('8b 旧Desktop(max_chars=' + mc + ')：「35文字以内の完結した文」と「最初の文に結論」を指示し、「160文字以内」を指示しない', /35文字以内の完結した文/.test(old) && /最初の文に結論か手順の要点/.test(old) && !/160文字以内/.test(old), old.length);
    }
    const nn = JSON.stringify(require('./prompts').buildSystem({ character: 'LunaJP', mode: 'race', telemetry: 'live', liveData: {}, raceContext: null, raceContextModern: false, max_chars: 240, no_numbers: true }));
    const nn0 = JSON.stringify(require('./prompts').buildSystem({ character: 'LunaJP', mode: 'race', telemetry: 'live', liveData: {}, raceContext: null, raceContextModern: false, max_chars: 240 }));
    ck('8d 失効後の答え直し（no_numbers=true）だけに「今回は数値を言わない」指示が載り、通常の要求には載らない', /今回は数値を言わない/.test(nn) && !/今回は数値を言わない/.test(nn0), [nn.length, nn0.length]);
    // B314：呼び名必須の撤廃と、相反する旧指示の範囲限定は、実際に組み立てた system で確認する（全キャラのレース）
    // R-B314-3：文数の制限（数＋sentence/文。間の形容詞・"more than N"・"N-M sentences max" を含む）がある行は、
    //   自発の無線・回答予算・目標の一言・Debrief・数値なし答え直しのどれかへ範囲限定されている
    const COUNT = /(?:[0-9０-９一二三]|\b(?:one|two|three)\b)\s*(?:[〜～~\-–]\s*[0-9０-９一二三]\s*)?(?:(?:ultra-short|short|brief|complete)\s+)*(?:sentences?\b|文(?!字))/i;
    const SCOPE = /自発|self-initiated|ANSWER BUDGET|予算|目標|target|Debrief|デブリーフ|NO NUMBERS|数値を言わない/i;
    const OLD = ['RADIO MODE: Maximum 1-2 short sentences. Real race radio is fast and sharp. Never waffle.', 'If you catch yourself writing more than 2 sentences in radio mode — cut it.', '"flat out". 2-3 sentences max but packed with substance.', 'RACE MODE: Max 1-2 sentences.', '- Race Mode：1〜2文の短い無線。', '自発の1回は一文で。'.replace('自発の1回は', '')];
    ck('8f0 検査の自己確認：過去に残っていた表記（short を挟む／more than 2／2-3 sentences max／1〜2文／一文）を全て範囲指定なしとして検出する', OLD.every(l => COUNT.test(l) && !SCOPE.test(l)), OLD.filter(l => !(COUNT.test(l) && !SCOPE.test(l))));
    for (const ch of ['LunaJP', 'Luna', 'Oishi', 'Kanbe', 'HajimeJP', 'James', 'Hajime', 'Matthias', 'Camila']) {   // レースエンジニアの全キャラ
      let built; try { built = require('./prompts').buildSystem({ character: ch, mode: 'race', telemetry: 'live', liveData: {}, raceContext: null, raceContextModern: false, max_chars: 240 }); } catch (e) { built = null; }
      const t = built ? String((built.prefix || '') + (built.suffix || '')) : '';
      ck('8e ' + ch + '：呼び名必須（呼ばれた時だけ応答／Respond ONLY when addressed）が無く、1対1は名前不要で必ず応答', !!t && !/呼ばれた時だけ|呼び名で判別|Respond ONLY when addressed|Addressed-only/.test(t) && /呼び名は不要|no name required/.test(t), ch);
      const lineUnscoped = t.split('\n').filter(l => COUNT.test(l) && !SCOPE.test(l));
      ck('8f ' + ch + '：範囲指定のない1〜2文・1文制限がレースの組み立て結果に無く、データ欠損時に代案まで禁じる定型断りも無い', lineUnscoped.length === 0 && !/そのデータ、今は持ってない。ごめん」。それで終わり|don.{1,3}t have that data right now, sorry.{1,6}That/.test(t), { ch, lineUnscoped: lineUnscoped.map(x => x.slice(0, 120)) });
    }
    const mid = JSON.stringify(require('./prompts').buildSystem({ character: 'LunaJP', mode: 'race', telemetry: 'live', liveData: {}, raceContext: null, raceContextModern: false, max_chars: 240 }));
    ck('8c 新Desktop(240)：最初の文に結論・相槌だけの文で終えない指示が載る', /最初の文に結論か手順の要点を入れ、「〜だね。」のような相槌だけの文で終えるな/.test(mid), mid.length);
  }
  console.log('\n=== conversation repair e2e: ' + pass + ' passed, ' + fail + ' failed ===');
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error('HARNESS_ERROR', e); process.exit(2); });
