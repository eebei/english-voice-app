#!/usr/bin/env node
'use strict';

const fs = require('fs');
const WO017Scope = require('./tests-wo017-memory-scope-harness');
const vm = require('vm');
const renderer = fs.readFileSync('desktop/renderer.html', 'utf8');
const bridge = fs.readFileSync('irsdk-bridge/bridge.py', 'utf8');
const server = fs.readFileSync('server.js', 'utf8');

let pass=0, fail=0;
function check(label, ok){
  (ok?console.log:console.error)((ok?'✅ ':'❌ ')+label);
  ok?pass++:fail++;
}

check('RaceのFINISHEDだけsummary欠落時も自動デブリーフへ到達',
  renderer.includes("driverActivity==='FINISHED' && String(lastSessionType||'').toLowerCase().includes('race')")
  && renderer.includes('scheduleAutoDebrief(buildFallbackSessionSummary())'));
check('SessionNum変更でセッション単位のデブリーフ状態を再武装',
  renderer.includes('function resetSessionScopedReviewState(nextSessionNum=null)')
  && renderer.includes('nextSessionNum!==lastSessionNum')
  && renderer.includes('resetSessionScopedReviewState(nextSessionNum)')
  && renderer.includes('autoDebriefStarted=false;'));
check('最終順位はconfirmedだけを表示しlive順位で補完しない',
  renderer.includes('clean.finish_pos_confirmed=clean.finish_pos_confirmed===true;')
  && renderer.includes('clean.finish_pos=clean.finish_pos_confirmed?validFinishPosition(clean.finish_pos):null;')
  && renderer.includes('finish_pos_confirmed:false'));
check('FINISHED後着summaryを完全データへ差し替える',
  renderer.includes('autoDebriefData=data;')
  && renderer.includes('data=sanitizeSessionEvidence(data);')
  && renderer.includes('const reviewData=autoDebriefData||data||buildFallbackSessionSummary();')
  && renderer.includes('function reconcileEvidenceSummary(data)'));
check('自動デブリーフは8秒後にdebriefへ切替',
  renderer.includes("switchMode('debrief')")
  && renderer.includes('},8000);'));
check('Practice/Qualifyは任意レビューカードを表示',
  renderer.includes('function offerSessionReview(data)')
  && renderer.includes('Practice / Qualifying evidence ready'));
check('必須Q&Aは一問ずつ回答を記録',
  renderer.includes('function recordEvidenceAnswer(text)')
  && renderer.includes('askEvidenceQuestion()'));
check('結果帯別の具体質問をローテーション',
  renderer.includes('raceTop:') && renderer.includes('raceMid:') && renderer.includes('raceLow:')
  && renderer.includes('pickRotatingQuestion(resultPool)')
  && renderer.includes("history.slice(-3).includes(q)"));
check('同条件の過去申告は次回の一点確認になり、質問票を繰り返さない',
  renderer.includes('function buildMemoryAwareDebriefFollowup(data)')
  && renderer.includes('selectDebriefFollowUp(loadEvidenceRecords()')
  && renderer.includes('DEBRIEF_FOLLOWUP_HISTORY_KEY')
  && renderer.includes("phase:'debrief_followup_selected'")
  && renderer.includes('return [memoryFollowup.question];'));
check('今回の事故・pit・ペースを定型質問より先に一問だけ使う',
  renderer.includes('インシデントは${incidents}点')
  && renderer.includes('pitEvents[0].entry_lap')
  && renderer.includes('後半は前半より平均${loss}秒落ちている'));
check('デブリーフ質問は一度に一問だけ',
  renderer.includes("return [pickRotatingQuestion(resultPool)].filter(Boolean).slice(0,1);"));
check('表彰台以外も結果の前に労う',
  renderer.includes('お疲れ。まずは無事に戻ってきたね。')
  && renderer.includes('good work bringing it back'));
check('製品評価は低頻度で提示し回答有無だけ中央計測',
  renderer.includes('function shouldAskProductFeedback()')
  && renderer.includes('7*24*60*60*1000')
  && renderer.includes("usageCount('feedback_prompted')")
  && renderer.includes("usageCount('feedback_answered')"));
check('デブリーフ導線を提示・開始・完了・中断で計測',
  ['debrief_offered','debrief_started','debrief_completed','debrief_dismissed']
    .every(k=>renderer.includes(`usageCount('${k}')`)));
check('回答完了時にドライバー申告記憶を自動保存',
  renderer.includes('const autoSaved=autoSaveEvidenceMemory();')
  && renderer.includes("buildEvidenceRecord('driver_reported')"));
check('確認操作は新規保存ではなく同一記憶を昇格',
  renderer.includes("buildEvidenceRecord('confirmed_by_driver')")
  && renderer.includes('records[index]=stored;') && renderer.includes('created_at:records[index].created_at||record.created_at'));
check('記憶削除は自動保存済みレコードを明示的に除去',
  renderer.includes('onclick="discardEvidenceMemory()"')
  && renderer.includes('function discardEvidenceMemory()'));
check('質問途中でも終了できRace復帰時はガイドを解除',
  renderer.includes('id="debrief-guide-cancel"')
  && renderer.includes("if(newMode==='race' && evidenceDebrief) dismissEvidenceDebrief();"));
check('guided PTT/typed回答も利用量を計測',
  renderer.includes("usageCount(inputSource==='ptt'?'ptt':'typed');\n    const evidenceResult=recordEvidenceAnswer(text);"));
check('保存成功表示は書込み後の再読込とreceipt一致が必須',
  renderer.includes("reason:'readback_mismatch'")
  && renderer.includes("pw_memory_last_receipt_v2")
  && renderer.includes('if(!result.saved||!result.verified) return false;'));
check('抗議やエンジニア交換は走行申告として保存しない',
  renderer.includes('function isEvidenceAnswerCandidate(text)')
  && renderer.includes('エンジニア.*(?:交換|変え|解雇)')
  && renderer.includes("evidenceResult==='not_answer'"));
check('Lunaの誤案内への抗議をデブリーフ回答として保存しない',
  renderer.includes('初めてじゃない|前にも走|前回も走|回答持っていない'));
const candidateFn=renderer.match(/function isEvidenceAnswerCandidate\(text\)\{[\s\S]*?\n\}/);
if(candidateFn){
  const candidateContext={evidenceDebrief:{index:0,feedbackIndex:-1},String};
  vm.runInNewContext(candidateFn[0],candidateContext);
  check('実コードで「初めてじゃない」は回答候補にならない',
    candidateContext.isEvidenceAnswerCandidate('ルナ、今回初めてじゃない。前にも走ったよ')===false);
  check('実コードで通常の走行回答は引き続き保存候補になる',
    candidateContext.isEvidenceAnswerCandidate('接触を避けた後にタイヤを傷めた')===true);
}else{
  check('実コードで抗議と通常回答を分離する',false);
}
const questionsFn=renderer.match(/function buildEvidenceQuestions\(data\)\{[\s\S]*?\n\}/);
if(questionsFn){
  // WO018：buildEvidenceQuestionsは実debrief-outcome module経由のcanonical質問を先に見る（helperも実原文）。
  const questionContext={lastSessionType:'Race',Array,Number,Math,Object,String,Set,JSON,
    evidenceCopy:()=>({raceLow:[],raceMid:[],raceTop:[]}),evidenceLanguage:()=> 'ja'};
  questionContext.window=questionContext;questionContext.globalThis=questionContext;
  vm.runInNewContext(fs.readFileSync('desktop/debrief-outcome.js','utf8'),questionContext);
  for(const name of ['debriefOutcomeModule','outcomeFirstQuestion']){
    const fn=renderer.match(new RegExp('function '+name+'\\(\\)?[^\\n]*\\{[\\s\\S]*?\\n\\}'));
    if(fn) vm.runInNewContext(fn[0],questionContext);
  }
  vm.runInNewContext(questionsFn[0],questionContext);
  const contextual=questionContext.buildEvidenceQuestions({event_type:'Race',incidents:4,
    pit_events:[{entry_lap:8}]});
  check('実コードで点数から接触やピットとの因果関係を断定しない',
    contextual.length===1 && /インシデントは4点/.test(contextual[0]) && /内訳はまだ確認できていない/.test(contextual[0]) && !/接触|8周目/.test(contextual[0]));
  // Bridgeがpenaltyと分類済みの停止（発生race/session付き）は、本人に「予定どおり？」と分類させない。
  const pen={schema_version:1,pit_event_id:'p1',race_instance_id:'sub:1',session_num:0,driver_pit_sequence:1,
    entry_lap:8,execution_relation:'penalty',penalty_evidence:{state:'true'}};
  const canonical=questionContext.buildEvidenceQuestions({event_type:'Race',incidents:4,race_instance_id:'sub:1',
    session_num:0,pit_events:[pen]});
  check('WO018 実コードでcanonical penaltyを先に聞き、分類を本人に求めない',
    canonical.length===1 && /8周目の停止はペナルティだった/.test(canonical[0]) && !/予定どおり、前倒し/.test(canonical[0]));
}else{
  check('実コードで事実ベース質問を生成する',false);
}
check('過去申告は絶対API URLで取得しローカル確認後にACKを待つ',
  renderer.includes("fetch(API_BASE+'/api/memory/import-seeds'")
  && renderer.includes("await fetch(API_BASE+'/api/memory/import-seeds/ack'")
  && renderer.includes('local read-back mismatch; ACK withheld'));
check('診断文はOverlayのドライバー発話経路へ入らない',
  renderer.includes('function diagnosticLog(tag, text)')
  && renderer.includes("if(type!=='ai' && type!=='user') return")
  && !renderer.includes("convoLog('driver'"));
check('PTT文字・音声は直近の物理PTT-downなしでは拒否',
  renderer.includes('rejected ptt_text without a recent physical PTT-down')
  && renderer.includes('rejected ptt_audio without a recent physical PTT-down'));
check('rapid PTTは次質問の回答枠へ進めない',
  renderer.includes('evidenceDebrief.acceptAfter=Date.now()+1200;')
  && renderer.includes("kind:'debrief_question'")
  && renderer.includes("speakQueue.some(q=>q && q.kind==='debrief_question')")
  && renderer.includes('if(isSpeaking || questionPending || Date.now() < (evidenceDebrief.acceptAfter||0))'));
const recordFn = renderer.match(/function recordEvidenceAnswer\(text\)\{[\s\S]*?\n\}/);
if(recordFn){
  // WO018：回答前に実evidenceReviewBound（本人・race binding）を通る。同じ本人・race不明のreview。
  const rapidContext={
    evidenceDebrief:{active:true,index:0,acceptAfter:0,answers:[],questions:['Q1','Q2','Q3'],ownerRef:'user:1',data:{}},
    speakQueue:[{kind:'debrief_question'}],isSpeaking:false,Date,
    addMsg:()=>{},askEvidenceQuestion:()=>{},document:{getElementById:()=>({})},
    pushMsg:()=>{},speak:()=>{},evidenceCopy:()=>({wait:'wait'}),
    localMemoryOwnerRef:()=> 'user:1',currentMemoryRaceScope:()=>null,diagnosticLog:()=>{},dismissEvidenceDebrief:()=>{}
  };
  const boundFn=(renderer.match(/function evidenceReviewBound\(review\)\{[\s\S]*?\n\}/)||[''])[0];
  vm.runInNewContext(boundFn+'\n'+recordFn[0],rapidContext);
  rapidContext.recordEvidenceAnswer('連打回答');
  check('実コードで質問待機中の回答indexは進まない',rapidContext.evidenceDebrief.index===0);
}else{
  check('実コードで質問待機中の回答indexは進まない',false);
}
check('個人・コース・車両スコープを保持',
  renderer.includes('driver:userName')
  && renderer.includes('track:memoryTrack')
  && renderer.includes('car:memoryCar'));
check('保存側もdriver/track/car欠損をfail-closed',
  renderer.includes('if(!userName || !memoryTrack || !memoryCar)'));
check('破損localStorageは対象keyだけ自動復旧',
  renderer.includes('function loadEvidenceRecords()')
  && renderer.includes('localStorage.removeItem(key)'));
check('保存済み証拠を次回同条件のプロンプトへ配線',
  renderer.includes('buildSessionEvidenceNote()')
  && renderer.includes('Evidence from matching sessions')
  && renderer.includes('同条件のセッション記憶'));
check('未確認記憶も作業仮説として次回へ配線',
  renderer.includes("r.confidence==='confirmed_by_driver'?promptCopy.confirmed:promptCopy.reported")
  && renderer.includes('ドライバー申告は次回に使える作業仮説'));
check('ドライバー・コース・車両が未確定ならmemory参照をfail-closed',
  renderer.includes("if(!userName || !track || !car) return '';")
  && renderer.includes('if(r.driver!==userName) return false;')
  && renderer.includes('layer.matches(lastTrack,lastCarModel||lastCarClass'));
check('記憶は90日で失効し現在の結論として扱わない',
  renderer.includes('const maxAgeMs=90*24*60*60*1000;')
  && renderer.includes('現在も正しいという結論ではない')
  && renderer.includes('not proof that it is still true'));

const memoryStart=renderer.indexOf('function evidenceReviewId(data)');
const memoryEnd=renderer.indexOf('function offerSessionReview(data)',memoryStart);
if(memoryStart>=0&&memoryEnd>memoryStart){
  const store=new Map();
  const usage=[];
  const memoryContext={
    evidenceDebrief:{active:false,recordId:'',data:{event_type:'Practice',track:'Monza',car_model:'GT3',total_laps:8},questions:['Q1','Q2'],answers:['front entry','raise rear']},
    userName:'Driver',usageSessionId:'usage-1',lastSessionNum:2,lastSessionType:'Practice',lastTrack:'Monza',lastCarModel:'GT3',lastCarClass:'GT3',
    sessionPurpose:'practice',Date,
    sanitizeSessionEvidence:d=>d,validFinishPosition:v=>v||null,
    localStorage:{getItem:k=>store.get(k)||null,setItem:(k,v)=>store.set(k,v),removeItem:k=>store.delete(k)},
    loadEvidenceRecords:()=>JSON.parse(store.get('pw_session_evidence')||'[]'),
    enforceMemorySpeechReferences:()=>{},
    usageCount:k=>usage.push(k),saveStrategyObjectiveFromDebrief:()=>null,
    evidenceCopy:()=>({missing:'missing',failed:'failed',saved:'saved',discarded:'discarded'}),
    evidenceLanguage:()=> 'en',addMsg:()=>{},dismissEvidenceDebrief:()=>{},diagnosticLog:()=>{},
    // WO017：振り返り記録は本人（実localMemoryOwnerRef）と発生race identityを持つ。
    currentMemoryUserId:()=> 'driver-1'
  };
  // WO018：保存recordはrace_outcome（実debrief-outcome module経由）も持つ。
  memoryContext.window=memoryContext;
  const outcomeModuleFn=(renderer.match(/function debriefOutcomeModule\(\)\{[\s\S]*?\n\}/)||[''])[0];
  const reviewBoundFn=(renderer.match(/function evidenceReviewBound\(review\)\{[\s\S]*?\n\}/)||[''])[0];
  memoryContext.currentMemoryRaceScope=()=>null;
  vm.runInNewContext(WO017Scope.source(renderer)+fs.readFileSync('desktop/debrief-outcome.js','utf8')+'\n'
    +outcomeModuleFn+'\n'+reviewBoundFn+'\n'+renderer.slice(memoryStart,memoryEnd),memoryContext);
  // 振り返りは開始時の本人（実localMemoryOwnerRef）に束縛される。
  memoryContext.evidenceDebrief.ownerRef=memoryContext.localMemoryOwnerRef();
  const first=memoryContext.autoSaveEvidenceMemory();
  let rows=JSON.parse(store.get('pw_session_evidence')||'[]');
  check('実コードで回答完了時に仮記憶が1件作られる',first&&rows.length===1&&rows[0].confidence==='driver_reported');
  const P = require('./desktop/pddp.js');
  const correction = P.raceLessonCorrection('課題はペースに変更');
  Object.assign(memoryContext.evidenceDebrief.data, { race_instance_id: 'sub:319-old' });
  memoryContext.evidenceDebrief.raceLesson = correction;
  const corrected = memoryContext.autoSaveEvidenceMemory();
  const reuse = P.raceLessonBriefing(memoryContext.loadEvidenceRecords(), {
    ownerRef: memoryContext.localMemoryOwnerRef(), raceId: 'sub:319-new', track: 'Monza', car: 'GT3', lang: 'ja'
  });
  check('319 実保存から再取得した訂正を次戦のブリーフィングで利用する',
    corrected && /ドライバーが選んだ課題.*安定したラップ/.test(reuse));
  memoryContext.evidenceDebrief.answers[0]='front entry revised';
  memoryContext.autoSaveEvidenceMemory();
  rows=JSON.parse(store.get('pw_session_evidence')||'[]');
  check('実コードで同一走行の再回答は重複せず上書き',rows.length===1&&rows[0].qa[0].answer==='front entry revised');
  memoryContext.confirmEvidenceMemory();
  rows=JSON.parse(store.get('pw_session_evidence')||'[]');
  check('実コードで確認後も1件のまま信頼度だけ昇格',rows.length===1&&rows[0].confidence==='confirmed_by_driver');
  memoryContext.discardEvidenceMemory();
  rows=JSON.parse(store.get('pw_session_evidence')||'[]');
  check('実コードで削除後は記憶が残らない',rows.length===0);
}else{
  check('Spec B記憶関数を実コードから抽出',false);
}
check('停止・グリッドでは発話安全窓を無効化',
  bridge.includes('_speech_speed >= 5.0')
  && bridge.includes('_set_speak_gate(speak_window_ok, _speech_gate_active)'));
check('Speed/操作値欠損は走行中fail-safe',
  bridge.includes('_speech_speed is None or _speech_speed >= 5.0')
  && bridge.includes('_speech_controls_known'));
check('デブリーフ切替時に保留音声を解放',
  renderer.includes('speakGateActive=false; speakWindowOk=true; drainQueue();'));
check('モード切替では古い通常発話を捨て安全手順だけ保持',
  renderer.includes('q.prio<=SPEAK_PRIO.P1_HAZARD || q.immediate===true')
  && renderer.includes('currentSpeakPrio>SPEAK_PRIO.P1_HAZARD'));
check('完成文があれば次文を途中で切らない',
  server.includes('if (emittedText && unicodeLength(sentence) > remaining)'));
check('社外秘の内部名称をUI・実装へ露出しない',
  !renderer.includes(['PITWALL','Q&A','Memory'].join(' '))
  && !bridge.includes(['PITWALL','Q&A','Memory'].join(' ')));

console.log(`\nEvidence debrief: ${pass}/${pass+fail}`);
if(fail) process.exit(1);
