#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════
# 出荷前チェック（2026-07-20 新設）
#   きっかけ：`data` と `msg` を書き間違えた1行が websocket ハンドラを殺し、
#   Lunaが喋るたびに接続が切れて、ドライバーの問いかけに一切答えられなくなった。
#   予選が丸ごと無駄になった。機械が一瞬で見つけられる種類のミスだった。
#   ビルド前に必ず通す。ここを通らないものは出荷しない。
# ═══════════════════════════════════════════════════════════════
set -uo pipefail
fail=0

echo "── Python: 未定義変数・構文（pyflakes）"
# Required checker failure must not disappear through grep's exit status.
if out=$(python3 ci/preflight_static.py 2>&1); then
  echo "   ✅ 未定義変数・構文エラーなし"
else
  echo "   ❌ checker未実行または致命的な問題あり"; echo "$out"; fail=1
fi

echo "── JavaScript: 構文"
for f in prompts.js server.js engineer-card.js desktop/memory-action-layer.js desktop/strategy-playbook.js desktop/pit-strategy-compare.js desktop/field-snapshot.js desktop/car-lookup.js desktop/undercut-forecast.js desktop/fuel-window.js desktop/race-rules.js; do
  if node --check "$f" 2>&1 | head -3; then echo "   ✅ $f"; else echo "   ❌ $f"; fail=1; fi
done

echo "── renderer.html 内のスクリプト構文"
PREFLIGHT_WORK="$(mktemp -d "${TMPDIR:-/tmp}/pitwall-preflight.XXXXXX")" || exit 2
trap 'rm -rf "$PREFLIGHT_WORK"' EXIT
if python3 - <<'PYCODE' > "$PREFLIGHT_WORK/renderer.js"
import re
html=open('desktop/renderer.html').read()
scripts=re.findall(r'<script[^>]*>(.*?)</script>', html, re.S)
inline=[s for s in scripts if s.strip()]
if not inline: raise ValueError('renderer inline script missing')
print('\n;\n'.join(inline))
PYCODE
then
  if node --check "$PREFLIGHT_WORK/renderer.js"; then echo "   ✅ renderer"; else echo "   ❌ renderer 構文エラー"; fail=1; fi
else
  echo "   ❌ renderer script抽出失敗"; fail=1
fi

echo "── preflight検査器の正負対照（checker欠落・構文不正の偽GREEN防止）"
if python3 ci/tests_preflight_gates.py; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; fail=1; fi

echo "── 発話ディレクターの競合テスト"
if node tests-speak-priority.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-speak-priority.js 2>&1|tail -5; fail=1; fi

echo "── 非同期割り込みテスト（本番コードを抽出して実行）"
if node tests-speak-async.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-speak-async.js 2>&1|tail -6; fail=1; fi

echo "── TTS/Audio失敗経路の診断計装テスト（2026-07-23 Codex再指摘 P0/P1）"
if node tests-tts-fail-logging.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-tts-fail-logging.js 2>&1|grep "❌"|head -6; fail=1; fi

echo "── 発話レイテンシー／fate trace契約（公開前実測ゲート）"
if node tests-speech-latency-trace.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-speech-latency-trace.js 2>&1|grep "❌"|head -6; fail=1; fi

echo "── usageSessionId初期化テスト（TDZ再発防止・2026-07-23 Codex再指摘）"
if node tests-usage-session-init.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-usage-session-init.js 2>&1|tail -10; fail=1; fi

echo "── Google使用量のレース帰属テスト（2026-07-23 Codex再指摘）"
if node tests-usage-google-attribution.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-usage-google-attribution.js 2>&1|tail -15; fail=1; fi

echo "── Cost Telemetry自動回収・再送・利用文脈分類（2026-07-26）"
if node tests-cost-telemetry.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-cost-telemetry.js 2>&1|tail -15; fail=1; fi

echo "── 原価ゲート全契約・Windows cost-meter同梱（恒久出荷ゲート）"
if node tests-cost-gate.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-cost-gate.js 2>&1|tail -15; fail=1; fi

echo "── Shadow PITWALL Credits台帳・原価換算・二重減算防止（2026-08-03）"
if node tests-shadow-credits.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-shadow-credits.js 2>&1|tail -15; fail=1; fi

echo "── 2モード化・Practice振り返り（Build 243）"
if node tests-practice-mode.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-practice-mode.js 2>&1|tail -15; fail=1; fi

echo "── Update Gate即時遮断・並列確認（2026-07-26）"
if node tests-update-gate-latency.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-update-gate-latency.js 2>&1|tail -15; fail=1; fi

echo "── F1型レース無線・反射短文化（2026-07-26）"
if node tests-radio-brevity.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-radio-brevity.js 2>&1|tail -20; fail=1; fi

echo "── Luna発話安全窓・舵角/ブレーキゲート（2026-07-27）"
if node tests-speech-window.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-speech-window.js 2>&1|tail -20; fail=1; fi

echo "── Telemetry Truth Gate・完全ラップタイム（2026-07-30）"
if node tests-telemetry-truth-gate.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-telemetry-truth-gate.js 2>&1|tail -20; fail=1; fi

echo "── 時間制レース残り時間・燃料・首位GAP Truth Gate（2026-08-02）"
if node tests-timed-race-truth.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-timed-race-truth.js 2>&1|tail -20; fail=1; fi

echo "── iRacing検出済み・ライブテレメトリ待ち診断（2026-07-28）"
if node tests-iracing-detection.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-iracing-detection.js 2>&1|tail -20; fail=1; fi

echo "── デブリーフ自動記憶・明示保存結果契約（2026-07-27）"
if node tests-memory-wiring.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-memory-wiring.js 2>&1|tail -20; fail=1; fi

echo "── PTT即時録音・短音声診断（2026-07-27）"
if node tests-ptt-capture.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-ptt-capture.js 2>&1|tail -20; fail=1; fi

echo "── Desktop設定永続化・会話画面復帰（2026-07-27）"
if node tests-desktop-state.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-desktop-state.js 2>&1|tail -20; fail=1; fi

echo "── Windows NSIS installer・旧更新URL互換（2026-07-27）"
if node tests-nsis-installer.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-nsis-installer.js 2>&1|tail -20; fail=1; fi

echo "── 戦略質問ガード（Phase A1・静的＋実コード）"
if node tests-strategy-guard.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-strategy-guard.js 2>&1|grep "❌"|head -5; fail=1; fi

echo "── 8/8実走失敗ログ再現・Intent実行エンジニア（Build 255）"
if node tests-engineer-card.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-engineer-card.js 2>&1|grep "❌"|head -10; fail=1; fi

echo "── 8/15八木さん12h：PACE誤配線・同一スティント反復抑止"
if node tests-live-pace-repetition.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-live-pace-repetition.js; fail=1; fi
echo "[V3 Local Intent Router]"
if node tests-local-intent-router.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-local-intent-router.js; fail=1; fi

echo "── Build 279 前後GAP即答・変化時だけの能動GAP（2026-08-23）"
if python3 -m unittest irsdk-bridge/tests_gap_call_policy.py irsdk-bridge/tests_gap_delivery_guard.py irsdk-bridge/tests_gap_trend_wiring.py >/dev/null 2>&1 \
  && node tests-speech-window.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 -m unittest irsdk-bridge/tests_gap_call_policy.py irsdk-bridge/tests_gap_delivery_guard.py irsdk-bridge/tests_gap_trend_wiring.py; node tests-speech-window.js; fail=1; fi

echo "── 8/23 Build 279アホ回答・古いGAP実走失敗の固定再生（Build 280）"
if node tests-build280-20260823-replay.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-build280-20260823-replay.js; fail=1; fi

echo "── レース形式→Plan A/B/C事前戦略・ライブ切替（次期Build）"
if node tests-strategy-playbook.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-strategy-playbook.js 2>&1|tail -15; fail=1; fi

echo "── A/B/C常時比較→Driver戦略質問・単一推薦配線（次期Build）"
if node tests-strategy-call-routing.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-strategy-call-routing.js 2>&1|tail -20; fail=1; fi
echo "▶ 戦略室の質問候補・比較回答・freshness・実画面入力"
if node tests-strategy-question-candidates.js; then echo "   ✅ 合格"; else echo "   ❌ 不合格"; fail=1; fi

echo "── Memory Action Layer 履歴統合→自発戦略→3周更新（次期Build）"
if node tests-memory-action-layer.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-memory-action-layer.js 2>&1|tail -20; fail=1; fi

echo "── Memory V2 ローカル再読込・履歴投入ACK契約（Build 255）"
if node tests-evidence-debrief.js >/dev/null 2>&1 && node tests-memory-import.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-evidence-debrief.js 2>&1|grep "❌"|head -10; node tests-memory-import.js; fail=1; fi

echo "── Luna自己反省記憶：保存→次回ブリーフィング出口"
if node tests-luna-self-memory.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-luna-self-memory.js; fail=1; fi

echo "── /api/chat HTTP統合テスト（stream/non-stream応答契約・P0-1再発防止）"
if node tests-chat-http.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-chat-http.js 2>&1|grep "❌"|head -5; fail=1; fi

echo "── requireAdminテスト（?secret=廃止・timingSafeEqual・2026-07-23 Codexレビュー）"
if node tests-require-admin.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-require-admin.js 2>&1|grep "❌"|head -10; fail=1; fi

echo "── Stripe支払い失敗→即時利用停止・再請求成功時の復帰"
if node tests-stripe-entitlement-stop.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-stripe-entitlement-stop.js; fail=1; fi

echo "── \$9.99 Starter Pass：一回払い・30日失効・利用量権利"
if node tests-starter-pass-contract.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-starter-pass-contract.js; fail=1; fi

echo "── iRSDK共有メモリヘッダー定数（合成メモリ・P0-2再発防止）"
if python3 irsdk-bridge/tests_irsdk_mem.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_irsdk_mem.py 2>&1|grep "❌"|head -5; fail=1; fi

echo "── レース終了状態機械（R1・2026-07-21 Codex指示）"
if python3 irsdk-bridge/tests_race_lifecycle.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_race_lifecycle.py 2>&1|grep "❌"|head -5; fail=1; fi

echo "── 同クラスfail-closedゲート（R2・2026-07-21 Codex指示）"
if python3 irsdk-bridge/tests_class_map.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_class_map.py 2>&1|grep "❌"|head -5; fail=1; fi

echo "── F2Time入力契約（R3・2026-07-21 Codex指示）"
if python3 irsdk-bridge/tests_f2time_contract.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_f2time_contract.py 2>&1|grep "❌"|head -5; fail=1; fi

echo "── bridge.py 本番配線（director_active/SessionNum reset/Last5-3-1・2026-07-21 Codex再指摘）"
if python3 irsdk-bridge/tests_bridge_lifecycle_wiring.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_bridge_lifecycle_wiring.py 2>&1|grep "❌"|head -8; fail=1; fi

echo "── judge_call LLM間引きゲート（2026-07-23 Codex設計）"
if python3 irsdk-bridge/tests_judge_llm_gate.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_judge_llm_gate.py 2>&1|grep "❌"|head -8; fail=1; fi

echo "── SessionInfo cap 診断計装（Unit 0・2026-07-24 Codex指示）"
if python3 irsdk-bridge/tests_session_info_extent.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_session_info_extent.py 2>&1|grep "❌"|head -8; fail=1; fi

echo "── Session ResultsPositions正式順位（2026-08-02）"
if python3 irsdk-bridge/tests_session_results.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_session_results.py; fail=1; fi

echo "── Driver Handoff / Inactive Driver 認識（Unit E0・2026-07-26 Codex指示）"
if python3 irsdk-bridge/tests_driver_handoff.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_driver_handoff.py 2>&1|grep "❌"|head -8; fail=1; fi

echo "── Chief Engineer Mode v0：耐久引き継ぎ・Fuel Window T-1動線"
if node tests-chief-engineer-mode.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-chief-engineer-mode.js 2>&1|grep "❌"|head -8; fail=1; fi

echo "[Chief Engineer: cross-PC relay]"
if node tests-chief-cross-pc.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-chief-cross-pc.js 2>&1|tail -15; fail=1; fi

echo "── Final Lap総合首位・壁時計モデル（Unit 1・2026-07-26）"
if python3 irsdk-bridge/tests_final_lap.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_final_lap.py 2>&1|grep "❌"|head -8; fail=1; fi

echo "── Final Lap本番配線・dispatch確定契約（Unit 1・2026-07-26）"
if python3 irsdk-bridge/tests_final_lap_wiring.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_final_lap_wiring.py 2>&1|grep "❌"|head -8; fail=1; fi

echo "── 耐久燃料L単位band・dispatch確定契約（Unit 2・2026-07-26）"
if python3 irsdk-bridge/tests_fuel_strategy.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_fuel_strategy.py 2>&1|grep "❌"|head -8; fail=1; fi

echo "── Build 272 現在スティント燃料・複数ストップ・スプラッシュ動線"
if python3 irsdk-bridge/tests_endurance_fuel.py >/dev/null 2>&1 && node tests-endurance-radio.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_endurance_fuel.py; node tests-endurance-radio.js; fail=1; fi

echo "── Final Lap authority→耐久燃料本番配線（Unit 2・2026-07-26）"
if python3 irsdk-bridge/tests_fuel_strategy_wiring.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_fuel_strategy_wiring.py 2>&1|grep "❌"|head -8; fail=1; fi

echo "── Session Authority純粋契約（Unit 3・2026-07-26）"
if python3 irsdk-bridge/tests_session_authority.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_session_authority.py 2>&1|grep "❌"|head -8; fail=1; fi

echo "── SessionInfo→renderer→prompt権威配線（Unit 3・2026-07-26）"
if python3 irsdk-bridge/tests_session_authority_wiring.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_session_authority_wiring.py 2>&1|grep "❌"|head -8; fail=1; fi

echo "── E0×Final Lap×燃料×Session Authority統合契約（2026-07-26）"
if python3 irsdk-bridge/tests_phase_ab_integration.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_phase_ab_integration.py 2>&1|grep "❌"|head -8; fail=1; fi

echo "── Phase B ピットロス通常区間差引・中央値/IQR（2026-07-29）"
if python3 irsdk-bridge/tests_pit_loss_calibrator.py >/dev/null 2>&1 && python3 irsdk-bridge/tests_pit_loss_wiring.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_pit_loss_calibrator.py; python3 irsdk-bridge/tests_pit_loss_wiring.py; fail=1; fi

echo "── Phase C ピット復帰順位・blend shadow forecast（2026-07-30）"
if python3 irsdk-bridge/tests_pit_exit_forecaster.py >/dev/null 2>&1 && python3 irsdk-bridge/tests_pit_exit_forecaster_wiring.py >/dev/null 2>&1 && python3 irsdk-bridge/tests_pit_cycle_tracker.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_pit_exit_forecaster.py; python3 irsdk-bridge/tests_pit_exit_forecaster_wiring.py; python3 irsdk-bridge/tests_pit_cycle_tracker.py; fail=1; fi

echo "── Phase P 本人Practice Profile（IBT/設定指紋・ローカル限定）"
if python3 irsdk-bridge/tests_practice_profile.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_practice_profile.py; fail=1; fi

echo "── Strategy Plan所有・Pit Loss配線（Build 255）"
if python3 irsdk-bridge/tests_strategy_plan_wiring.py >/dev/null 2>&1 && python3 irsdk-bridge/tests_strategy_options.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_strategy_plan_wiring.py; python3 irsdk-bridge/tests_strategy_options.py; fail=1; fi
echo "▶ 戦略室の通常/アンダー/オーバー順位比較と入口通過境界"
if python3 irsdk-bridge/tests_strategy_position_comparison.py; then echo "   ✅ 合格"; else echo "   ❌ 不合格"; fail=1; fi

echo "── Bridge再計算トリガー配線（静的検査・Build 266 Phase E）"
if python3 irsdk-bridge/tests_bridge_recalculation_wiring.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_bridge_recalculation_wiring.py 2>&1|tail -15; fail=1; fi

echo "── 再計算→desktop向けstrategy_options同期（実execute_recalculation実行・2026-09-16 Codex MD#1差戻し対応）"
if python3 irsdk-bridge/tests_bridge_strategy_options_recalc_sync.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_bridge_strategy_options_recalc_sync.py 2>&1|tail -20; fail=1; fi

echo "── Build 232 実走ハードニング（TTS・話法・ピット・燃料・更新）"
if node tests-build232-hardening.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-build232-hardening.js; fail=1; fi

echo "── Build 236 Race権威・燃料回答・Luna安全話法（2026-07-29）"
if node tests-build236-race-authority.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-build236-race-authority.js; fail=1; fi

echo "── セッション証拠デブリーフ・本人確認Memory（2026-07-28）"
if node tests-evidence-debrief.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-evidence-debrief.js; fail=1; fi

echo "── 指名ライバルCarIdx固定・GAP非代用（2026-08-02）"
if node tests-named-rival.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-named-rival.js; fail=1; fi

echo "── 全7キャラクター 判断・記憶・安全契約共通化（2026-07-29）"
if node tests-character-capability-parity.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-character-capability-parity.js; fail=1; fi

echo "── Fuel authority・BoP容量・結果/debrief fail-close（2026-07-29）"
if node tests-fuel-authority.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-fuel-authority.js; fail=1; fi

echo "── Weekend authority・予選fail-close・Luna話法・修理時間（2026-07-29）"
if python3 irsdk-bridge/tests_weekend_authority.py >/dev/null 2>&1 && node tests-weekend-authority.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_weekend_authority.py; node tests-weekend-authority.js; fail=1; fi

echo "── Build 244 初回telemetry・LIVE truth gate（恒久出荷ゲート）"
if python3 irsdk-bridge/tests_startup_liveness.py >/dev/null 2>&1 && node tests-telemetry-liveness.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_startup_liveness.py; node tests-telemetry-liveness.js; fail=1; fi

echo "── Build 245 上位クラス実接近・簡潔ラップ発話"
if python3 irsdk-bridge/tests_multiclass_approach.py >/dev/null 2>&1 && node tests-build245-radio.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_multiclass_approach.py; node tests-build245-radio.js; fail=1; fi

echo "── Build 277 セットアップ無線の間合い・八木さんログ由来5項目（2026-08-19）"
if node tests-yagi-log-regressions.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-yagi-log-regressions.js 2>&1|grep "❌"|head -8; fail=1; fi

echo "── 課金API全経路の認証・5日アクセス期限（2026-08-19 恒久ゲート）"
if node tests-five-day-access.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-five-day-access.js 2>&1|tail -6; fail=1; fi

echo "── デプロイ反映の確認手段（/api/version・verify-deploy.sh・2026-08-19）"
if node tests-deploy-verification.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-deploy-verification.js 2>&1|grep "❌"|head -8; fail=1; fi

echo ""
echo "※ サーバー側（server.js/prompts.js/engineer-card.js/auth.js）を変更した場合は、"
echo "   push 後に ./verify-deploy.sh を実行して本番への反映を確認すること。"
echo "   preflight が見ているのは手元のコードであって、本番に届いたかではない。"

echo "── 記憶→戦略 スライス1：入口→出口トンネル（2026-08-25）"
if node tests-session-memory-tunnel.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-session-memory-tunnel.js 2>&1|grep "❌"|head -8; fail=1; fi

echo "── G1 GAP数値権威：値・方向・対象車の同時確定（2026-08-25）"
if python3 irsdk-bridge/tests_gap_authority.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_gap_authority.py 2>&1|tail -12; fail=1; fi

echo "── G2 GAP鮮度：再生直前の照合（14秒の旧数値を再生しない・2026-08-25）"
if node tests-gap-freshness.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-gap-freshness.js 2>&1|grep "❌"|head -8; fail=1; fi

echo "── Gate 5道具：artifact検査が落ちるべき時に落ちるか（2026-08-26）"
if node tests-artifact-verification.js >/dev/null 2>&1 && python3 ci/tests_artifact_gate.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-artifact-verification.js 2>&1|grep "❌"|head -8; python3 ci/tests_artifact_gate.py; fail=1; fi

echo "── Gate 6受け皿：起動時module診断が全runtime moduleを見ているか（2026-08-26）"
if node tests-runtime-module-status.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-runtime-module-status.js 2>&1|grep "❌"|head -8; fail=1; fi

echo "── スライス2 Decision ID：提案→pit exit→blend→終了→採点→翌回発話（2026-08-25）"
if node tests-decision-memory-tunnel.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-decision-memory-tunnel.js 2>&1|grep "❌"|head -8; fail=1; fi

echo "── スライス3 サーバー正本：auth分離・sanitize・表示/訂正/削除/保持期間（2026-08-25）"
if node tests-decision-memory-server.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-decision-memory-server.js 2>&1|grep "❌"|head -8; fail=1; fi

echo "── G5 GAP回答の出口：質問→queue待ち→TTS開始で旧数値を再生しない（2026-08-25）"
if node tests-gap-answer-queue.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-gap-answer-queue.js 2>&1|grep "❌"|head -8; fail=1; fi

echo "── 燃料pit timing単一権威：総不足とpit-now分離（2026-08-27）"
if node tests-fuel-timing-authority.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-fuel-timing-authority.js; fail=1; fi

echo "── 運転スタイルV1：60Hz縮約→除外→比較→確認記憶（2026-08-27）"
if python3 irsdk-bridge/tests_driving_style.py >/dev/null 2>&1 && node tests-driving-style-v1.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_driving_style.py; node tests-driving-style-v1.js; fail=1; fi

echo "── Team Plan：ブリーフィング合意→実測→交代→受信→レース後（2026-08-29）"
if node tests-team-plan.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-team-plan.js 2>&1|grep "❌"|head -10; fail=1; fi

echo "── Phase F：前後相対ペース authority・GAP訂正保留・単一snapshot（2026-08-29）"
if node tests-phase-f-trackside.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-phase-f-trackside.js 2>&1|grep "❌"|head -10; fail=1; fi
echo "▶ 後方車の接近予測・PTT・自発無線"
for rear_test in tests-pace-evidence.js tests-rear-rival-forecast.js tests-rear-rival-forecast-renderer.js tests-rear-rival-proactive-renderer.js; do
  if out=$(node "$rear_test" 2>&1); then echo "   ✅ $rear_test"; else echo "   ❌ $rear_test"; echo "$out"; fail=1; fi
done

if out=$(python3 irsdk-bridge/tests_b322_pace_anchor.py 2>&1); then echo "   ✅ 322 pace anchor (Bridge)"; else echo "   ❌ 322 pace anchor (Bridge)"; echo "$out"|tail -10; fail=1; fi

echo "── 8/30 RB Ring実走：null→0根絶・交通/ブレンドのpit誤爆（Build 291 replay）"
if out=$(node tests-build291-20260830-replay.js 2>&1); then
  echo "   ✅ 全ケース合格"
else
  echo "   ❌ 不合格"; echo "$out"; fail=1
fi

echo "── Build 291 修正2：会話成立・反射イベント統合（2026-08-30）"
if node tests-build291-fix2.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-build291-fix2.js 2>&1|grep "❌"|head -10; fail=1; fi

echo "── PDDP v1：実測→主因一つ→次レース／欠損非捏造・訂正反映・横取り禁止"
if node tests-pddp.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-pddp.js; fail=1; fi

echo "── 8/31 Spielberg実走 P0：Incidents不明の捏造・ドライバー自由文のecho（型①⑤）"
if node tests-conversation-truth-p0.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-conversation-truth-p0.js 2>&1|grep "❌"|head -10; fail=1; fi

echo "── 8/31 RBR実走：ドライバーの「ボックス」を機械が覆さない（型③④）"
if node tests-driver-pit-command.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-driver-pit-command.js 2>&1|grep "❌"|head -10; fail=1; fi

echo "── bridge.py スコープ衝突（9/2 Build 292 実走クラッシュの再発防止）"
if python3 irsdk-bridge/tests_scope_collisions.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_scope_collisions.py 2>&1|grep "❌"|head -6; fail=1; fi

echo "── 9/2 Le Mans 実走再生（summary不達・終了後燃料発話・残り2周）"
if python3 irsdk-bridge/tests_lemans_20260902_replay.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_lemans_20260902_replay.py 2>&1|grep "❌"|head -8; fail=1; fi

echo "── 会話記憶Box v2：訂正16/16・集約順序・旧値撤回・権威なし反射0（2026-09-03）"
if node tests-conversation-memory-box.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-conversation-memory-box.js 2>&1|grep "❌"|head -8; fail=1; fi

echo "── callAPI 実行型：ストリーム完了で会話Boxへ保存され、次ターンの訂正が成立するか"
if node tests-callapi-stream-memory.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-callapi-stream-memory.js 2>&1|grep "❌"|head -8; fail=1; fi

echo "── 実走コーパス再生：4セッション68件をcallAPI→Box→仮想発話まで通す"
if node tests-conversation-corpus-replay.js >/dev/null 2>&1; then echo "   ✅ 68件再生合格"; else echo "   ❌ 不合格"; node tests-conversation-corpus-replay.js 2>&1|grep "❌"|head -8; fail=1; fi

echo "── Luna Memory Brain：Le Mans固定sessionの検索→注入→実回答→再保存→次ターン"
if node tests-memory-brain.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-memory-brain.js 2>&1|grep "❌"|head -8; fail=1; fi
if node tests-memory-brain-renderer.js >/dev/null 2>&1; then echo "   ✅ 実rendererの評価配送を確認"; else echo "   ❌ Memory Brain renderer不合格"; node tests-memory-brain-renderer.js; fail=1; fi

echo "▶ 実在テスター名が発話へ混入していないか（Build 294-297 で八木さん固定）"
if out=$(node tests-no-real-names-in-speech.js 2>&1); then echo "   ✅ ${out##*[}"; else echo "   ❌ 不合格"; node tests-no-real-names-in-speech.js 2>&1|tail -6; fail=1; fi

echo "▶ 表示と音声の一致（Overlay＝TTS・会話Box汚染防止）"
if out=$(node tests-gap-display-sync.js 2>&1); then echo "   ✅ ${out##*[}"; else echo "   ❌ 不合格"; node tests-gap-display-sync.js 2>&1|tail -6; fail=1; fi

echo "▶ Build 298 実走 replay（①PDDP ②GAP ③残周回 ④Plan/Memory）"
if out=$(node tests-build298-race-replay.js 2>&1); then echo "   ✅ ${out##*[}"; else echo "   ❌ 不合格（Codex事後Gate 4系統・修正中）"; node tests-build298-race-replay.js 2>&1|tail -8; fail=1; fi

echo "▶ 訂正検出の境界（Codex Gate 4 反例・独立オラクル）"
if node tests-dispute-boundaries.js >/dev/null 2>&1; then echo "   ✅ 15ケース合格"; else echo "   ❌ 不合格"; node tests-dispute-boundaries.js 2>&1|tail -5; fail=1; fi

echo "▶ Build 315：Monza実走の会話再生"
if out=$(node tests-b315-monza-conversation.js 2>&1); then echo "   ✅ ${out##*=== }"; else echo "   ❌ 不合格"; node tests-b315-monza-conversation.js 2>&1|tail -8; fail=1; fi

echo "▶ Build 315：給油後の残り周回の中心／上側と、給油前の待機音声の失効"
if out=$(python3 irsdk-bridge/tests_b315_post_stop_count.py 2>&1); then echo "   ✅ ${out##*Ran }"; else echo "   ❌ 不合格"; echo "$out"|tail -8; fail=1; fi
if out=$(node tests-b315-pit-expiry.js 2>&1); then echo "   ✅ ${out##*=== }"; else echo "   ❌ 不合格"; node tests-b315-pit-expiry.js 2>&1|tail -8; fail=1; fi

echo "▶ Build 315：前後の秒差はSDKの推定到達時間から（実poll replay）"
if out=$(python3 irsdk-bridge/tests_b315_relative_gap.py 2>&1); then echo "   ✅ ${out##*Ran }"; else echo "   ❌ 不合格"; echo "$out"|tail -8; fail=1; fi

echo "▶ Build 315：未確認の数値の手前の文は捨てない（実renderer）"
if out=$(node tests-b315-truth-discard.js 2>&1); then echo "   ✅ ${out##*=== }"; else echo "   ❌ 不合格"; node tests-b315-truth-discard.js 2>&1|tail -8; fail=1; fi

echo "▶ Build 315：定型返答へ誤って落ちた会話（カード・画面側ルーター）"
if out=$(node tests-b315-monza-cards.js 2>&1); then echo "   ✅ ${out##*=== }"; else echo "   ❌ 不合格"; node tests-b315-monza-cards.js 2>&1|grep "❌"|head -8; fail=1; fi

echo "▶ Build 315：給油後の再停止案は、数周の節約で消さない（実poll replay）"
if out=$(python3 irsdk-bridge/tests_b315_keep_stop.py 2>&1); then echo "   ✅ 合格"; else echo "   ❌ 不合格"; echo "$out"|tail -12; fail=1; fi

echo "▶ Build 315：会話ログの点検（発言と返答の対応・自動候補のみ）"
if out=$(python3 irsdk-bridge/tests_b315_conversation_review.py 2>&1); then echo "   ✅ 合格"; else echo "   ❌ 不合格"; echo "$out"|tail -12; fail=1; fi

echo "▶ Build 315：全車記録の名前・header・レースごとの分離"
if out=$(python3 irsdk-bridge/tests_b315_log_identity.py 2>&1); then echo "   ✅ 合格"; else echo "   ❌ 不合格"; echo "$out"|tail -12; fail=1; fi

echo "▶ 9月Luna-only表示：他キャラクターは2027年予定・選択不可"
if out=$(node tests-luna-2027-ui.js 2>&1); then echo "   ✅ ${out##*[}"; else echo "   ❌ 不合格"; node tests-luna-2027-ui.js 2>&1|tail -8; fail=1; fi

echo "▶ 提案→合意ブリッジ：Plan B/C提案とpit_plan正本の一致（2026-09-13）"
if out=$(node tests-proposal-agreement-bridge.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|tail -20; fail=1; fi

echo "▶ Bridge戦略提案の製品経路：data event→発話→onSpoken→合意→Bridge応答送信（2026-09-17）"
if out=$(node tests-bridge-strategy-proposal-roundtrip.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|tail -20; fail=1; fi

echo "▶ 燃料の履歴フォールバック：strategyFuelEvidenceのanswerFuel梯子への配線（2026-09-14）"
if out=$(node tests-fuel-history-fallback.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|tail -20; fail=1; fi
echo "▶ 過去燃費→時間レース推定→Driver回答（保存/訂正/配送binding）"
if out=$(node tests-fuel-memory-planning.js 2>&1); then echo "   ✅ 製品経路回帰合格"; else echo "   ❌ 不合格"; echo "$out"|tail -20; fail=1; fi

echo "▶ 履歴暫定native契約とdebrief根拠/予測/実績の保存境界"
if out=$(python3 irsdk-bridge/tests_history_reference_planning.py 2>&1); then echo "   ✅ native履歴契約合格"; else echo "   ❌ 不合格"; echo "$out"|tail -20; fail=1; fi
if out=$(node tests-history-reference-debrief.js 2>&1); then echo "   ✅ $out"; else echo "   ❌ 不合格"; echo "$out"|tail -20; fail=1; fi
if out=$(node tests-history-reference-renderer.js 2>&1); then echo "   ✅ $out"; else echo "   ❌ 不合格"; echo "$out"|tail -20; fail=1; fi

echo "▶ 過去燃費から始まる同一本相談（normal/AI：訂正・自然同意・ACK・BOX・pit・debrief・次race）"
mkdir -p "${PREFLIGHT_HISTORY_EVIDENCE_DIR:-${TMPDIR:-/tmp}}"
for history_mode in normal ai; do
  history_ai=0
  if [[ "$history_mode" == ai ]]; then history_ai=1; fi
  if out=$(WO019_AI_RACE="$history_ai" HISTORY_E2E_OUTPUT="${PREFLIGHT_HISTORY_EVIDENCE_DIR:-${TMPDIR:-/tmp}}/history-consultation-${history_mode}.json" python3 irsdk-bridge/tests_history_consultation_e2e.py 2>&1); then
    echo "   ✅ ${history_mode}: 同相談の実回答・音声・native実行・結果保存・次race取得合格"
  else
    echo "   ❌ ${history_mode}: 同相談不合格"; echo "$out"|tail -30; fail=1
  fi
  if out=$(WO019_AI_RACE="$history_ai" HISTORY_NEGATIVE_CASES=ack_retry,delete_bare,delete_delayed,correct_delayed,current_sample,worsening,faster_pace,sdk_gap,driver_change,commit_failed HISTORY_NEGATIVE_OUTPUT="${PREFLIGHT_HISTORY_EVIDENCE_DIR:-${TMPDIR:-/tmp}}/history-negatives-${history_mode}.json" python3 irsdk-bridge/tests_history_consultation_negatives.py 2>&1); then
    echo "   ✅ ${history_mode}: retry/削除/訂正/通常sample/燃費悪化/速い当日pace/gap/driver/commit負例合格"
  else
    echo "   ❌ ${history_mode}: 履歴相談の負例不合格"; echo "$out"|tail -50; fail=1
  fi
done

echo "▶ AI走行のprocess custody（native command/ACK/BOX、復元禁止、commit失敗）"
if out=$(python3 irsdk-bridge/tests_process_custody.py 2>&1); then echo "   ✅ Bridge custody契約合格"; else echo "   ❌ 不合格"; echo "$out"|tail -20; fail=1; fi
if out=$(node tests-process-custody.js 2>&1); then echo "   ✅ $out"; else echo "   ❌ 不合格"; echo "$out"|tail -20; fail=1; fi

echo "▶ 終了結果の完了周/計測周/clean最速・遅着保存境界"
if out=$(python3 irsdk-bridge/tests_summary_metric_boundary.py 2>&1); then echo "   ✅ Bridge summary境界合格"; else echo "   ❌ 不合格"; echo "$out"|tail -20; fail=1; fi
if out=$(node tests-summary-metric-boundary.js 2>&1); then echo "   ✅ $out"; else echo "   ❌ 不合格"; echo "$out"|tail -20; fail=1; fi

echo "▶ 残り周回のdriver訂正保留：fixture e09（申告 vs SDK を区別し条件付きで答える・2026-09-14）"
if out=$(node tests-laps-dispute-hold.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|tail -20; fail=1; fi

# WO-019: Road Atlanta one-consultation product E2E (real Bridge poll/handler + whole renderer
# VM + real server; IO doubles only). Machine connection only — not a field/LLM/audio gate.
# Guard cuts (--cuts, ~30 min) are run per release candidate, not here.
echo "── terminal readbackのnative record binding（frame進行・失効・scope/epoch/TTL）"
if node tests-terminal-readback-binding.js; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; fail=1; fi

echo "▶ WO019 Road Atlanta一本の相談 E2E（実Bridge×全Renderer×実server、IOのみ模擬）"
if out=$(python3 irsdk-bridge/tests_wo019_road_atlanta_e2e.py 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格（exit2=HARNESS_ERROR）"; echo "$out"|grep -E "❌|HARNESS"|head -20; fail=1; fi
echo "▶ 戦略室 実Bridge→全Renderer→数値一致/音声completed/較正欠損（旧のlocal回答の検査。全車snapshot(U1)を無効にして旧経路を固定。U1有効時は計算パケットが有効なら戦略相談はLUNAへ渡る＝U2のE2Eが検査）"
if PITWALL_FIELD_LOG=0 python3 irsdk-bridge/tests_strategy_room_e2e.py; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; fail=1; fi
echo "▶ 戦略室 AI race fallback：比較3案と較正欠損"
if PITWALL_FIELD_LOG=0 WO019_AI_RACE=1 STRATEGY_ROOM_COMPARISON_ONLY=1 STRATEGY_ROOM_E2E_OUTPUT="${PREFLIGHT_HISTORY_EVIDENCE_DIR:-/tmp}/strategy-room-ai.json" python3 irsdk-bridge/tests_strategy_room_e2e.py; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; fail=1; fi

# Build305 field repair: saved race conversation and audio lifetime through the complete Renderer.
echo "▶ 実走305修復：履歴会話・発話寿命・GAP予算"
for check in tests-historical-race-recall.js tests-historical-chat-http.js tests-speech-conversation-continuity.js; do
  if out=$(node "$check" 2>&1); then echo "   ✅ $check"; else echo "   ❌ $check"; echo "$out"|tail -25; fail=1; fi
done
for check in tests_gap_radio_budget.py tests_gap_frequency_e2e.py tests_historical_recall_e2e.py tests_speech_conversation_e2e.py; do
  if out=$(python3 "irsdk-bridge/$check" 2>&1); then echo "   ✅ $check"; else echo "   ❌ $check"; echo "$out"|tail -25; fail=1; fi
done

echo "▶ WO019 guard cut anchor到達性（全cut anchorが現sourceで一意）"
echo "▶ 同じ相談E2EをAI race fallback identityでも検証"
if out=$(WO019_AI_RACE=1 python3 irsdk-bridge/tests_wo019_road_atlanta_e2e.py 2>&1); then
  echo "   ✅ $(echo "$out"|tail -1)"
else
  echo "   ❌ AI race不合格（exit2=HARNESS_ERROR）"; echo "$out"; fail=1
fi
if out=$(python3 irsdk-bridge/tests_wo019_road_atlanta_e2e.py --anchors 2>&1); then echo "   ✅ anchors一意"; else echo "   ❌ anchor drift"; echo "$out"|grep "❌"; fail=1; fi
echo "▶ WO019 post-stop Plan／宣言有効期間／意図pair"
if python3 irsdk-bridge/tests_wo019_post_stop_plan.py >/dev/null 2>&1 && python3 irsdk-bridge/tests_wo019_declaration_window.py >/dev/null 2>&1 && python3 irsdk-bridge/tests_b314_repeat_stop.py >/dev/null 2>&1 && node tests-wo019-intent-pairs.js >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; python3 irsdk-bridge/tests_wo019_post_stop_plan.py 2>&1|tail -5; python3 irsdk-bridge/tests_wo019_declaration_window.py 2>&1|tail -5; python3 irsdk-bridge/tests_b314_repeat_stop.py 2>&1|tail -5; node tests-wo019-intent-pairs.js; fail=1; fi
# WO-020: trace / queue metrics / Support export (E2E W01-W06 run inside the WO019 E2E above)
# and the runtime coverage contract shared by all three Windows build workflows. Source and
# synthetic/asar evidence only — a real PyInstaller/Windows artifact is checked in CI.
echo "▶ WO020 観測recorder／Bridge trace unit（時計異常・上限・allowlist・重複・境界）"
if node tests-wo020-observability.js >/dev/null 2>&1 && python3 irsdk-bridge/tests_wo020_bridge_trace.py >/dev/null 2>&1; then echo "   ✅ 全ケース合格"; else echo "   ❌ 不合格"; node tests-wo020-observability.js 2>&1|grep "❌"; python3 irsdk-bridge/tests_wo020_bridge_trace.py 2>&1|grep "❌"; fail=1; fi
echo "▶ WO020 runtime coverage（Bridge import graph・renderer script・3 workflow契約、故意欠落RED）"
out2=''
if out=$(python3 ci/runtime_coverage.py source --require-workflows 2>&1) && out2=$(python3 ci/tests_runtime_coverage.py 2>&1); then echo "   ✅ $(echo "$out"|head -1|cut -c1-140)"; echo "   ✅ $(echo "$out2"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|head -8; echo "$out2"|grep "❌"|head -10; fail=1; fi
# WO-021: Build identity (bridge.py Build = tracked build-info.json, marked unbuilt; one reader for
# title/Support/badge/usage) and the retired Node bridge. The source/workflow drift checks run in
# the WO020 runtime coverage step above; E2E I01 runs inside the WO019 E2E.
echo "▶ WO021 Build identity reader（実main.js label・packaged同一性・未Build印・欠損）"
if out=$(node tests-wo021-build-identity.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ WO001 Road Atlanta fixture（現契約regression、characterization廃止）"
if out=$(node tests-wo001-road-atlanta-fixture.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep -E "❌|HARNESS"|head -10; fail=1; fi
echo "▶ WO018 debrief outcome（after＋guard cut、旧treeは不在なら比較不能として数えない）"
if out=$(node tests-wo018-debrief-outcome.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ STR-001 戦略比較の計算器（手計算対照・合成の交通反転・保存レース再生・未来情報の非混入）"
if out=$(node tests-str001-compare.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ STR-001 Bridge competitors[].on_pit の契約（車ID・同一frame・観測時刻・不明はNone。実ソースの式を偽の配列で評価）。Bridge(bridge.py)の変更はBridge buildの出荷対象"
if python3 -m py_compile irsdk-bridge/bridge.py && out=$(python3 irsdk-bridge/tests_str001_competitor_on_pit.py 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|tail -10; fail=1; fi
echo "▶ STR-001 実入口の通し（実renderer→実router→実server.js→実speak。SDK/Audio/Bridge本体は偽。旧Build306は固定応答で終端する対照を別に持つ）"
if out=$(node tests-str001-entry-e2e.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi

echo "▶ U1 全車snapshot：Bridge側（実IRacingReaderの型どおり読取・世代検証／実poll_iracing再生／実ファイル記録／上限・回転・書込み失敗・詰まり）。bridge.py/field_snapshot.py/irsdk_mem.pyはBridge build出荷対象"
if python3 -m py_compile irsdk-bridge/field_snapshot.py irsdk-bridge/bridge.py irsdk-bridge/irsdk_mem.py && out=$(python3 irsdk-bridge/tests_u1_field_snapshot.py 2>&1); then echo "   ✅ $(echo "$out"|tail -3|tr '\n' ' ')"; else echo "   ❌ 不合格"; echo "$out"|grep -E "FAIL|ERROR"|head -10; fail=1; fi
echo "▶ U1 全車snapshot：通し（実bridge→実ファイル→実renderer受信→読み戻し一致・偽造拒否・旧rendererへ無害）"
if out=$(node tests-u1-field-snapshot-e2e.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ U2/U3 全車snapshotからの「今／次周／燃料の限界」比較（手計算・交通・実U1ログ=鈴鹿決勝・富士再現・拒否。実U1ログが無い環境ではC節を『未実施』と表示）"
if out=$(node tests-u2-undercut-forecast.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ U2/U3 通し（実field_snapshot→実renderer→実server→LUNA提案/質問/「じゃあ次周なら？」→Truth Gate・偽造拒否。実U1ログが無い環境は『未実施』）"
if out=$(node tests-u2-undercut-e2e.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi

echo "▶ 給油ウィンドウ（Owner定義：給油後に持てる量≧出口からチェッカーまでの消費＋設定余裕。必要量と余裕は別。4周目の見込み・燃費サンプルの採否・再コールの判定。手計算・実ログ(鈴鹿)の採否）"
if out=$(node tests-fuel-window.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ 給油ウィンドウ監視 通し（実renderer：依頼→監視登録→戦略案更新でも保持→成立→一度だけ発話→実再生で確定／警告に譲って待機→破棄→再配送／ピット完了で旧提案・待機音声を失効→実残量で再計算／4周目の見込み→無音→更新→開通通知）"
if out=$(node tests-fuel-window-e2e.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi

echo "▶ 戦略の自発コール e2e（Driverの停止依頼で自発コールが止まる／仮定を話した相手が入った時の短い知らせ：観測=入った・欠測からの推定=入ったようだ・欠測中は言わない）"
if out=$(node tests-pit-calls-e2e.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi

echo "▶ レース設定（Owner指定：60分以内のショート耐久・給油1回を出所付きで保持／観測した形式が範囲の時だけ適用／Driverの確認・訂正はそのレース限り／余裕は周数×燃費）"
if out=$(node tests-race-rules.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ レース設定 e2e（実renderer：確認→訂正→別raceで初期化／範囲外・未確認は適用しない／ドライブスルーで給油回数を消費しない／給油後の返答と設定との衝突の明示）"
if out=$(node tests-race-rules-e2e.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ 会話修復 e2e（実renderer→実server→保存応答：FPS相談を誤撤回／足回り相談にしない・短い2〜3文で完結する回答・無言破棄しない・語途中で切らない・追質問が直前の回答につながる・追跡ログ）"
if out=$(node tests-conversation-repair-e2e.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ 本人finish後の話（B314 R-B314-7：保存値をそのまま尋ねる短い問いだけ即答／相談・振り返りは会話へ届き、数字を含む返答がそのまま話される。実renderer→実server→保存応答）"
if out=$(node tests-b314-finish-review-e2e.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ 燃料の許可容量（B314 Owner 11/29：今回のsessionの許可容量が正本。未取得を物理容量100%・過去の値で代用しない。Bridgeの取込み→Plan、実rendererの指示）"
if out=$(PITWALL_FIELD_LOG=0 python3 irsdk-bridge/tests_b314_fuel_capacity.py 2>&1) && out2=$(node tests-b314-fuel-capacity.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1) / $(echo "$out2"|tail -1)"; else echo "   ❌ 不合格"; echo "$out$out2"|grep "❌"|head -10; fail=1; fi
echo "▶ 行き詰まった時の返しと失敗の記録（B314 Owner 11/29：承認した言い方・聞き取りのせいにしない・折り返しを約束しない。原因／経路／後続を構造タグにし、解析で抜き出す）"
if out=$(node tests-b314-failure-reply.js 2>&1) && out2=$(python3 irsdk-bridge/tests_b314_failure_extract.py 2>&1); then echo "   ✅ $(echo "$out"|tail -1) / $(echo "$out2"|tail -1)"; else echo "   ❌ 不合格"; echo "$out$out2"|grep "❌"|head -10; fail=1; fi
echo "▶ Tool Useの停止（B314 C1 Owner 11/30：315へ延期。14問で道具の定義を渡さない・要約を話さない・燃料の質問は今の不足。実renderer→実server→保存応答）"
if out=$(node tests-b314-tool-use-off.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ 許可燃料量が取れない時のピットイン通知（B314 R-B314-15：燃料が尽きる前に不足と推定ピットタイミング（遅くとも何周目）を話す。量・設定値は出さない。実Bridge再生→実renderer）"
if out=$(node tests-b314-fuel-stop-notice.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ 1回の停止で届く距離の停止案（B314 R-B314-16：燃料が持つ周より前に、その周以内のピット周を話す。本当に1回で入らない距離は、届かない周も含めて確定案にしない。実Bridge再生→実renderer）"
if out=$(node tests-b314-one-stop-capacity.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ 左右の反射の音声（B314：固定の文は保存して再利用。取得中に期限が切れた・古いイベントは流さない。区間の時間を記録）"
if out=$(node tests-b314-reflex-audio.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ 残り周回の反例（B314 監督 11/29：時間の境界・35分・終了状態・周回レースの首位終了）"
if out=$(python3 irsdk-bridge/tests_b314_finish_counterexamples.py 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ LUNAへ送る入力（B314 Owner削除GO：一律の指導禁止・欠損で終える・推定の全面禁止・他キャラの例が、実renderer→実serverの送信に無い）"
if out=$(node tests-b314-luna-input-e2e.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ 予選フェーズ別無線（設計§24.16：準備・アウトラップ／アタック／終了後。アタック中は非緊急の自発発話を捨て、安全と返答は通す）"
if out=$(node tests-qualify-phase.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ 燃料の本人finish判定と給油後の再ピット抑止（B314 #1・#2：周内位置を引く／ぎりぎり・節約・再停止の区別／旧入庫案を話さない）"
if out=$(node tests-fuel-finish.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi

echo "▶ B316 GAP反射（GTP6/2秒・1.5秒段階の除去・相対秒差の出所・数値なし接近）"
if out=$(python3 irsdk-bridge/tests_b316_gap.py 2>&1); then echo "   ✅ $(echo "$out"|tail -3|tr '\n' ' ')"; else echo "   ❌ 不合格"; echo "$out"|tail -15; fail=1; fi
echo "▶ B316 ピット実測の保存（給油のみ適格・停止の二重計上なし・次session取得・訂正・予測誤差）"
if out=$(python3 irsdk-bridge/tests_b316_pit.py 2>&1); then echo "   ✅ $(echo "$out"|tail -3|tr '\n' ' ')"; else echo "   ❌ 不合格"; echo "$out"|tail -15; fail=1; fi
echo "▶ B316 ピット実測の戦略比較 通し（実renderer：初戦欠損・給油のみ・古い版の拒否・監視対象・訂正・予測と実結果）"
if out=$(node tests-b316-pit-e2e.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep -E "❌|FATAL"|head -10; fail=1; fi
echo "316 差戻し修復（実director・訂正の採点し直し）"
if out=$(python3 irsdk-bridge/tests_b316_repair.py 2>&1); then echo "   ✅ $(echo "$out"|tail -3|tr '\n' ' ')"; else echo "   ❌ 不合格"; echo "$out"|tail -15; fail=1; fi
echo "316 差戻し修復（実renderer入口）"
if out=$(node tests-b316-repair-e2e.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep -E "❌|FATAL"|head -10; fail=1; fi
echo "317 車番指定の他車の質問（実renderer入口）"
if out=$(node tests-b317-car-lookup.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep -E "❌|FATAL"|head -10; fail=1; fi
echo "318 実走原文から固定した会話の失敗入力（実renderer入口）"
if out=$(node tests-b318-field-repro.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep -E "❌|FATAL"|head -10; fail=1; fi
echo "▶ 320 P-1 ボックス位置はセッション内だけ（12/18 Monza原文の再現）"
if out=$(python3 irsdk-bridge/tests_b320_pit_box.py 2>&1); then echo "   ✅ $(echo "$out"|tail -3|tr '\n' ' ')"; else echo "   ❌ 不合格"; echo "$out"|tail -20; fail=1; fi
echo "▶ 320 P-2 監視車のピット進入と合流を各1回伝える"
if out=$(node tests-b320-pit-return.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep -E "❌|FATAL"|head -10; fail=1; fi
echo "▶ 320 統合（P-2通知とQ-1車番ペース回答を同じ画面で）"
if out=$(node tests-b320-integration.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep -E "❌|FATAL"|head -10; fail=1; fi
echo "▶ 322 車番の音声表記（画面は #4、JA音声は4号車、EN音声は car four。先頭ゼロの桁保持・文頭の#も消えない）"
if out=$(node tests-b322-car-number-speech.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ 322 タイヤ交換の相談は天候照会・訂正に流れず戦略相談へ届く（実renderer。明示的な訂正と単なる天候質問は従来どおり）"
if out=$(node tests-b322-tyre-consult.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ 322 アンダーカットの記録（根拠の追質問・変更時の代案・ピット後の答え合わせ）"
if out=$(node tests-b322-undercut-ledger.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
echo "▶ 321 耐久の診断文を出さない・給油直後は総不足だけで再入庫を言わない"
if out=$(node tests-b321-endurance-talk.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep "❌"|head -10; fail=1; fi
if out=$(cd irsdk-bridge && python3 -m unittest tests_b321_post_stop 2>&1); then echo "   ✅ 給油後の総不足はBOXにしない(Bridge)"; else echo "   ❌ 不合格"; echo "$out"|tail -8; fail=1; fi

echo "▶ 320 P-3 比較できない時に実測の不足と次に要るサンプルを言う"
if out=$(node tests-b320-pit-shortage.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep -E "❌|FATAL"|head -10; fail=1; fi
echo "▶ 318 Bridge反射統合（同じ車の再生前確認・別車通知の保持・停止車／左右並走の優先）"
if out=$(node tests-b318-reflex-integration.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|grep -E "❌|FATAL"|head -10; fail=1; fi
if out=$(node irsdk-bridge/tests_b316_server_start_log.js 2>&1); then echo "   ✅ $(echo "$out"|tail -1)"; else echo "   ❌ 不合格"; echo "$out"|tail -15; fail=1; fi

echo ""
if [ "$fail" -eq 0 ]; then echo "✅ source preflight合格（artifact・Windows・実走は別ゲート）"; else echo "❌ 出荷不可（上記を直すこと）"; fi
exit $fail
