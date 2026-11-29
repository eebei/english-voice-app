#!/usr/bin/env node
'use strict';

const fs = require('fs');
const vm = require('vm');
const renderer = fs.readFileSync('desktop/renderer.html', 'utf8');
const bridge = fs.readFileSync('irsdk-bridge/bridge.py', 'utf8');
const prompts = fs.readFileSync('prompts.js', 'utf8');
const CanonicalCache = require('./desktop/canonical-lifecycle-cache');
const StrategyProjection = require('./desktop/strategy-state-projection');
const { fixture: canonicalFixture } = require('./tests-canonical-lifecycle');

// WO014: telemetryTruthFallback()'s fuel/pit branches now read canonical
// authority via ensureStrategyState()/currentStrategyStateAPI() instead of
// composing a reply from the raw `live` argument (that raw composition was
// the exact "rawfallback" pattern WO014 closes elsewhere). The harness must
// wire a REAL canonicalLifecycleCache + strategy-state-projection instance
// (not a stub) so the fuel assertion below still proves a genuine
// source->consumer computation, not an echoed input.
function buildTruthGateFuelProjection(lapDistPct = 0) {
  const snap = canonicalFixture({ frame: 10 });
  snap.current_facts.lap_dist_pct = lapDistPct;   // 周内位置。0＝周の頭（4回の通過で4周分）
  snap.continuity.stable_scope = { race_instance_id: snap.race_instance_id, session_num: snap.session_num, driver_id: 1 };
  snap.current_facts.fuel_level_l = 12.83;
  snap.finish.remaining_after_current = 3;
  snap.finish.remaining_sf_crossings = 4;
  snap.recommendations = { fuel_strategy: { value: { avg_fuel_per_lap: 3.40325 }, role: 'reference',
    calculation_source: { session_time_s: 90, source_frame_sequence: 9 } } };
  const cache = CanonicalCache.create({ now: () => 0 });
  const g = cache.beginSocket();
  cache.hello(g, { type: 'connected', schema_version: 1, bridge_process_epoch: snap.bridge_process_epoch });
  if (!cache.receive(snap, g)) throw new Error('truth_gate_fuel_fixture_invalid');
  return StrategyProjection.create({ canonical: cache, now: () => 0 });
}

let pass = 0, fail = 0;
function check(label, ok) {
  (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + label);
  ok ? pass++ : fail++;
}

const claimFn = renderer.match(/function hasTelemetryOwnedVehicleClaim\(text, includeStrategyNumbers=false(?:, packetNumbers=null)?\)\{[\s\S]*?\n\}/);
check('車両状態claim検出関数を抽出', !!claimFn);
if(claimFn){
  const context={};
  vm.runInNewContext(claimFn[0], context);
  [
    'ボックスアウト。リミッターオフ。',
    'まだ中だね。給油中。',
    'Box here. Limiter on.',
    'Refuelling now.',
    'ピットまで100メートル。',
  ].forEach(text=>check('誤った状態遷移を遮断: '+text,
    context.hasTelemetryOwnedVehicleClaim(text)));
  check('戦略質問中の数値断定を遮断',
    context.hasTelemetryOwnedVehicleClaim('あと30L必要。', true));
  check('リッター表記の数値断定も遮断',
    context.hasTelemetryOwnedVehicleClaim('2リッター足りない。', true));
  check('自由会話が作った前方ギャップを遮断',
    context.hasTelemetryOwnedVehicleClaim('前0.6。詰まってきてる。', true));
  check('自由会話が作った順位を遮断',
    context.hasTelemetryOwnedVehicleClaim('現在P3。', true));
  check('自由会話が作ったラップタイムを遮断',
    context.hasTelemetryOwnedVehicleClaim('ベスト1:48.1。', true));
  check('通常会話の「1周目」は遮断しない',
    !context.hasTelemetryOwnedVehicleClaim('落ち着いて1周目を刻もう。'));
  [
    'うん、ボックス準備。',
    'この周ボックスね。',
    'Box prepared.',
    '前方停止車まで100メートル。',
    'リミッターオフにはしないで。',
    'Pit exit is not yet active.',
  ].forEach(text=>check('作戦・準備発話は許可: '+text,
    !context.hasTelemetryOwnedVehicleClaim(text)));
}

const truthFallbackFn = renderer.match(/function telemetryTruthFallback\(live, userText, isJP\)\{[\s\S]*?\n\}/);
check('Truth Gateの再計算fallbackを抽出', !!truthFallbackFn);
if(truthFallbackFn){
  // telemetryTruthFallback()のfuel/pit分岐は実canonical authority
  // （ensureStrategyState()/currentStrategyStateAPI()）を直接呼ぶ。以前の
  // harnessはこの2関数を定義せずcurrentStrategyStateAPI未定義のReferenceErrorで
  // 即exit1していた（WO014停止時引継ぎの既知blocker）。no-op stubでは
  // raw値をそのまま echo しただけになり、WO014が閉じた「raw fallback」契約と
  // 矛盾するため、実canonicalLifecycleCache + strategy-state-projectionを
  // 接続する（buildTruthGateFuelProjection）。これにより以下のfuel assertは
  // 「入力をそのまま返す」ことの検査ではなく、実canonical snapshotからの
  // 実計算（fuel 12.83L・avg 3.40L/周・残り4クロッシング→0.783L不足）が
  // 実canonical authority経由でtruth-gateのreplyへ正しく届くことの検査になる。
  const fuelProjection = buildTruthGateFuelProjection();
  const context={fmtDuration:()=>'',lastWeekendAuthority:null,sel:'LunaJP',
    currentCanonicalStrategyLive:(live)=>live,
    strategyProjection: fuelProjection,
    ensureStrategyState: fuelProjection.state,
    currentStrategyStateAPI: () => fuelProjection.api};
  vm.runInNewContext(truthFallbackFn[0], context);
  const reply=context.telemetryTruthFallback({
    fuel:12.83,
    fuel_strategy:{required_fuel_l:13.613,margin_l:-0.783,estimated_crossings_to_finish:4},
  },'2リッター 足りないってこと？',true);
  // 旧assertはraw live.fuel_strategyをそのまま文章へ埋め込むだけの実装を検査
  // していた（WO014が閉じた対象のraw fallbackそのもの）。現在の実装はその
  // raw引数を無視し、実strategyProjection.answerFuel()が同じ数値(12.83L
  // fuel、4クロッシング、0.783L不足)を実canonical snapshotから独立に再計算
  // して返す。旧assertを弱めるのではなく、実計算経路を要求する分だけ厳格化する。
  check('遮断後は実canonical計算で不足量と給油根拠を言い直す(raw fallbackではない)',
    reply==='現在燃料12.8L。Bridgeの燃費計算3.40L/周（10.0秒前）を暫定根拠にすると、完走まで4回のライン通過に対して0.8L不足する推定。');
  // 検査 R-B314-10：周の途中では走り終えた分を引く（即答・燃料の共通契約と同じ）。3.40325×(4−0.5)＝11.91L ≦ 12.83L → 足りる。
  { const mid = buildTruthGateFuelProjection(0.5);
    const answer = mid.api.answerFuel(mid.state(), { lang: 'ja' }).reply;
    check('周の途中の言い直しは周内位置を引く（不足と言わない）', answer.includes('この推定では足りる') && !answer.includes('不足')); }
  check('完走目標をtruth-gateが否定しない',
    context.telemetryTruthFallback({}, '無事完走を目指す。', true)==='うん、完走しよう。インシデントゼロでいこう。');
  check('フロントのフィーリングをtruth-gateが否定しない',
    context.telemetryTruthFallback({}, 'フロントが食わないな。', true)==='了解。無理に押さず、次の確認でフロントの状態を見よう。');
  const gapReply=context.telemetryTruthFallback({gap_ahead:0.2,gap_behind:1.7}, '後ろとギャップはどう？', true);
  check('8/24 GAP replay: Truth Gate replaces a blocked LLM gap with current Bridge gap',
    gapReply==='後ろ1.7秒。');
  check('8/27 best-lap replay rebuilds the blocked correct value instead of saying 了解',
    context.telemetryTruthFallback({best:470.356},'ベストラップ いくつ？',true)==='ベスト7分50秒356。');
  check('8/27 data-status replay reports the live link instead of saying 了解',
    context.telemetryTruthFallback({fuel:31},'ルナ データいってる？',true)==='データは来ている。');
  check('unknown numeric question asks for a short retry instead of false acknowledgement',
    context.telemetryTruthFallback({},'タイヤ何度？',true)!=='了解。');
}

const lapFn = renderer.match(/function lapTimeSpeechJP\(value\)\{[\s\S]*?\n\}/);
check('日本語ラップ発話関数を抽出', !!lapFn);
if(lapFn){
  const context={};
  vm.runInNewContext(lapFn[0], context);
  check('1分台も無線で分を保持',
    context.lapTimeSpeechJP('1:48.867') === '1分48秒867');
  check('1:06.630の日付誤読を避ける',
    context.lapTimeSpeechJP('1:06.630') === '1分6秒630');
  check('小数1桁もミリ秒へ正規化',
    context.lapTimeSpeechJP('1:48.1') === '1分48秒100');
  check('1:00.542は分を残す',
    context.lapTimeSpeechJP('1:00.542') === '1分0秒542');
  check('2分以上は分を残す',
    context.lapTimeSpeechJP('2:14.321') === '2分14秒321');
}

const speechFns = renderer.match(/function numberWordsEN\(n\)\{[\s\S]*?function phonetify\(text, lang\)\{[\s\S]*?\n\}/);
check('全言語TTSラップ変換関数を抽出', !!speechFns);
if(speechFns){
  const context={};
  vm.runInNewContext(speechFns[0], context);
  const cases=[
    ['ja-JP','ベスト 1:48.867','ベスト 1分48秒867'],
    ['ja-JP','ベスト 1:48.1','ベスト 1分48秒100'],
    ['ja-JP','ベスト 2:00.542','ベスト 2分0秒542'],
    ['en-GB','Best 1:48.867','Best one forty-eight point eight six seven'],
    ['de-DE','Bestzeit 1:48.867','Bestzeit eins achtundvierzig Komma acht sechs sieben'],
    ['pt-BR','Melhor 1:48.867','Melhor um quarenta e oito vírgula oito seis sete'],
  ];
  cases.forEach(([lang,input,expected])=>{
    const actual=context.phonetify(input,lang);
    check(`${lang} TTSからコロンを除去`, actual===expected && !actual.includes(':'));
  });
}

check('stream発話前にtruth gateを適用',
  renderer.includes("selMode==='race' && iracingLive && (hasTelemetryOwnedVehicleClaim(full, true, _pitCompareNumbers)")
  && renderer.includes("diagnosticLog('TELEMETRY_TRUTH_GATE'"));
check('bridgeがピット状態のSDK証拠を配信',
  bridge.includes("'on_pit_road': bool(onPit)")
  && bridge.includes("'player_track_surface': player_track_surface")
  && bridge.includes("'pit_service_status': pit_service_status"));
check('ラップ表示は完全なM:SS.mmm',
  bridge.includes('fmt_time(seconds) if seconds >= 60')
  && bridge.includes("'time_seconds': round(lapTime, 3)"));
check('プロンプトもSDK固定無線の権限境界を明記',
  prompts.includes('【車両状態の権限境界・最優先】')
  && prompts.includes('[VEHICLE-STATE AUTHORITY — HIGHEST PRIORITY]'));
check('Lunaの自然な一言と第二助言禁止',
  prompts.includes('「うん、」「そうね、」「その通りね、」')
  && prompts.includes('一般論・励まし・第二の助言を足すな'));

const {buildSystem}=require('./prompts');
const authority={track:'monza',car_model:'Mercedes-AMG GT3',session_type:'Race'};
const oishiSystem=buildSystem({character:'Oishi',mode:'race',telemetry:'live',
  sessionAuthority:authority,liveData:{best:108.867}});
const jamesSystem=buildSystem({character:'James',mode:'race',telemetry:'live',
  sessionAuthority:authority,liveData:{best:108.867}});
check('Oishi実生成promptから秒だけ規則を除去',
  !oishiSystem.prefix.includes('タイムは秒だけ言え')
  && oishiSystem.prefix.includes('タイムは完全な分:秒.ミリ秒'));
check('EN実生成promptは完全タイムへ一本化',
  jamesSystem.suffix.includes('[Preserve the complete lap time]')
  && !jamesSystem.suffix.includes('just the seconds')
  && !jamesSystem.suffix.includes('Never write a lap time with a colon'));
check('全キャラ相槌禁止を復元しLunaだけ例外',
  jamesSystem.prefix.includes('No acknowledgement fillers')
  && !jamesSystem.prefix.includes('No mechanical acknowledgement fillers'));
for(const character of ['James','Luna','Hajime','Kanbe','Oishi','HajimeJP','LunaJP','Matthias','Camila']){
  const system=buildSystem({character,mode:'race',telemetry:'live',
    sessionAuthority:authority,liveData:{best:108.867}});
  check(`${character}実生成promptに旧タイム/相槌規則なし`,
    !!system
    && !system.prefix.includes('タイムは秒だけ言え')
    && !system.prefix.includes('No mechanical acknowledgement fillers')
    && !system.suffix.includes('just the seconds')
    && !system.suffix.includes('Never write a lap time with a colon'));
}

// ★Build 266 Codex 差戻し⑤：質問と無関係な定型文("次のS/Fで燃料、残り、前後GAPを更新する")を
//   telemetryTruthFallback のデフォルト分岐から除去したことを確認する。
check('truth-gateデフォルト分岐から無関係な定型文が消えている',
  !renderer.includes('今は確認できる数値だけで答える。次のS/Fで燃料、残り、前後GAPを更新する。')
  && !renderer.includes('I will use only confirmed values and update fuel, remaining distance and gaps at the next S/F crossing.'));
check('truth-gateはドライバーの目標やフィーリングを否定しない',
  renderer.includes('うん、完走しよう。インシデントゼロでいこう。')
  && renderer.includes('了解。無理に押さず、次の確認でフロントの状態を見よう。')
  // ★2026-08-30 修正2：質問でない発話は従来どおり「了解。」。質問には汎用拒否では
  //   なく「何が未確定か」を返す契約へ変わった（BUILD291_FIX2_SCOPE.md P0 会話成立）。
  && renderer.includes("if(!looksLikeQuestion) return '了解。';")
  && !renderer.includes("その数値は確認できない。質問をもう一度短く教えて。"));
check('truth-gateの最終fallbackは無関係な燃料/GAP説明を足さない',
  !renderer.includes('了解。いまは数値が揃った時だけコールする。')
  && renderer.includes("if(!/[?]|\\b(?:what|where|when|how|which|can you|do you|is it|are we)\\b/i.test(asked)) return 'Copy.';")
  && !renderer.includes('I cannot confirm that value.'));
check('STT診断は全文を重複保存せずconfidenceと長さを記録',
  renderer.includes("diagnosticLog('PTT_STT_RESULT'")
  && renderer.includes('confidence:sttConfidence===null?null')
  && renderer.includes('chars:text.length'));

console.log(`\nTelemetry Truth Gate: ${pass}/${pass + fail}`);
if(fail) process.exit(1);
