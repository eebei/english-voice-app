#!/usr/bin/env python3
"""Build 255/256 wiring guard for owned plan, pit state and pit-loss telemetry."""
import sys
from pathlib import Path

SOURCE = Path(__file__).with_name("bridge.py").read_text(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).parent))
import bridge

checks = {
    "Plan A/B module imported": "import strategy_options as strategy_options_mod" in SOURCE,
    "Plan A/B is session scoped": "strategy_options = None" in SOURCE,
    "initial options use one snapshot": "strategy_options_mod.build_initial_plans(" in SOURCE,
    "initial options have proactive radio": "'trigger': 'initial_strategy_plans'" in SOURCE,
    "Plan A target has an automatic decision event": "'trigger': 'strategy_plan_decision'" in SOURCE,
    # Compare actual candidate target laps from one frame and rank at a shared
    # horizon. Comparing only each stop's different exit time is not causal gain.
    "Plan A/B/C compares same-frame candidate forecasts":
        "options_mod.compare_position_strategies(" in SOURCE
        and "position_forecasts=_position_forecasts" in SOURCE
        and "comparison_source=_comparison_source" in SOURCE
        and "decide_plan_at_target(" in SOURCE
        and "strategy_options_mod.build_position_forecasts(" in SOURCE,
    "conditional pit-cycle is excluded by comparator unit":
        "pit_cycle_position_used" in Path(__file__).with_name("strategy_options.py").read_text(encoding="utf-8"),
    "Plan B has a mandatory next-lap box trigger":
        'box_authority_delivery_mod.advance(' in SOURCE
        and "'trigger':'strategy_plan_box_call'" in Path(__file__).with_name('box_authority_delivery.py').read_text()
        and "inputs['current_lap']!=record.target_lap" in Path(__file__).with_name('box_authority_delivery.py').read_text(),
    # ★スライス2（2026-08-25）：リテラル一致から性質検査へ。
    #   守りたいのは「決定が id で追える」ことで、その id を保持する変数名ではない。
    #   さらに、broadcast した id と後段（pit exit / blend / session終了）へ
    #   引き継ぐ id が **同一である** ことまで見る＝以前より強い検査。
    # ★2026-09-16 Codex MD#4差戻し：decision_idの生成は`build_strategy_decision()`
    #   （本番関数、record['decision_id']=option_decision.get('decision_id')）へ移り、
    #   poll loopは`active_decision_id = _decision_plan['decision_id']`で受け取る。
    # ★2026-09-17 Codex MD#9残件差戻し：以前は`option_decision.get('decision_id')`
    #   （snapshot_id＋lapのみ・内容を見ない）をそのまま採用しており、同じsnapshot・
    #   同じlapのままconditionsだけ変わっても同一IDになっていた。今は
    #   `plan_actionable_signature()`と同じ6要素からdecision_idを導出する
    #   （`record['decision_id'] = ... % (..., _sig_hash)`）——内容が変われば必ず
    #   別IDになる。
    # ★WO-005：`active_decision_id`はもう`_decision_plan['decision_id']`を
    #   直接代入しない——`plan_lifecycle`へ登録/reuse/置換した後のcanonical
    #   active recordから`active_decision_id = _commit_active_record.decision_id`
    #   として読む（Lifecycleがreuseした場合はこのdecision_idが`_decision_plan`の
    #   ものと異なり得る——これはbug ではなく意図：Lifecycleが唯一のowner）。
    "Plan A/B decision is traced by decision id":
        "record['decision_id'] = " in SOURCE
        and "plan_actionable_signature(dict(record, selected_plan=selected))" in SOURCE
        and "active_decision_id = _commit_active_record.decision_id" in SOURCE,
    "decision id is carried to the outcome stages":
        SOURCE.count("'decision_id': active_decision_id") >= 2
        and SOURCE.count("'active_decision_id': active_decision_id") >= 2,
    "decision id is cleared on both session reset paths":
        "active_decision_id = _sig_reset['active_decision_id']" in SOURCE
        and "active_decision_id = _reset['active_decision_id']" in SOURCE,
    "options are exposed to telemetry": "'strategy_options': strategy_options" in SOURCE,
    "pit exit scores announced options": "strategy_options_mod.score_execution(" in SOURCE,
    "option outcome is traceable": "STRATEGY OPTIONS outcome:" in SOURCE,
    "plan state is session scoped": "strategy_plan_signature = None" in SOURCE,
    "plan revision changes on signature": "if _plan_signature != strategy_plan_signature:" in SOURCE,
    "plan records action and reason": "'action': _plan_action" in SOURCE and "'reason': _plan_reason" in SOURCE,
    "plan owns fuel setting": "'set_fuel_l': _plan_set_fuel" in SOURCE,
    "plan owns physical and conditional positions": "'physical_exit_position': _plan_physical" in SOURCE and "'conditional_cycle_position': _plan_cycle" in SOURCE,
    "telemetry exposes owned plan": "'strategy_plan': strategy_plan" in SOURCE,
    "telemetry exposes calibration": "'pit_loss_calibration': _pit_now_calibration" in SOURCE,
    "plan update is traceable": "STRATEGY PLAN update:" in SOURCE,
    "same-lap fuel burn is not double-counted after S/F":
        "recomputing required-current here" in SOURCE
        and "fuel - _fuel_strategy_live['required_fuel_l']" not in SOURCE,
    "post-stop fuel recalculates from the authoritative checker projection":
        "FUEL POST-PIT RECALC crossings=%s" in SOURCE
        and "'live_post_pit_recalculation': True" in SOURCE,
    # R-B314-12：上限の適用は refuel_setting_l へ移した。文字列でなく実際の値と、両方の呼び出し元を確認する。
    "fuel setting is capped by effective tank capacity":
        bridge.refuel_setting_l(60.2, 50) == 50 and bridge.refuel_setting_l(12.2, 50) == 13
        and bridge.refuel_setting_l(60.2, None) is None
        and "_set_fuel = refuel_setting_l(_requested_add, _max_setting)" in SOURCE
        and "_warning_set = refuel_setting_l(_warning_requested_add, _warning_max_set)" in SOURCE
        and "'one_stop_shortfall_l'" in SOURCE,
    "live switch inputs are exposed":
        "'battle_context': _battle_context" in SOURCE
        and "'pit_next_lap_forecast': _pit_next_forecast" in SOURCE
        and "'session_num': cur_snum" in SOURCE,
    "new drivers expose three-lap pace for first live playbook":
        "'driver_pace_median_s':" in SOURCE
        and "'driver_pace_sample_count':" in SOURCE,
    "fuel tenths and volatile forecast positions do not create plan revisions":
        "cur_snum, _plan_action, _plan_reason, _plan_set_fuel)" in SOURCE
        and "round(_plan_margin, 2)" not in SOURCE,
    "telemetry exposes lifecycle and pit phase":
        "'lifecycle_state': lifecycle_state" in SOURCE
        and "'pit_phase_state': _pit_phase_state" in SOURCE,
    "finished race gates the pit plan":
        "race_lifecycle.pit_plan_allowed(lifecycle_state)" in SOURCE,
    "SDK pit road owns pit-lane phase":
        bridge.derive_pit_phase('RACING', True, 6, None) == 'pit_lane',
    "pit exit owns out-lap until next S/F":
        bridge.derive_pit_phase('RACING', False, 6, 6) == 'out_lap',
    "next S/F returns normal racing phase":
        bridge.derive_pit_phase('RACING', False, 7, 6) == 'racing',
    "finish state overrides pit/out-lap state":
        bridge.derive_pit_phase('PLAYER_FINISHED', False, 7, 7) == 'finished',
}

failed = [name for name, ok in checks.items() if not ok]
for name, ok in checks.items():
    print(("✅ " if ok else "❌ ") + name)
if failed:
    raise SystemExit(1)
print(f"Strategy plan wiring: {len(checks)}/{len(checks)} passed")
