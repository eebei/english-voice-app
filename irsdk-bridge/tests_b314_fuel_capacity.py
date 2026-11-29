#!/usr/bin/env python3
"""B314 Owner 2026-11-29：燃料容量はそのsessionの許可容量だけが正本。

例の物理100L・許可50%/100%は検査用の数値（実車の公式容量ではない）。
取れない時は未取得のまま扱い、物理容量（100%）へ置き換えない。
"""
import re
import bridge
import fuel_strategy
import strategy_options
import fixed_target_authority

passed = failed = 0


def check(name, ok, detail=None):
    global passed, failed
    print(('✅ ' if ok else '❌ ') + name + ('' if ok else ' -> ' + repr(detail)))
    passed += ok
    failed += not ok


def info(physical=None, pct=None):
    lines = ['WeekendInfo:', ' TrackName: x', 'DriverInfo:', ' DriverCarIdx: 0']
    if physical is not None:
        lines.append(' DriverCarFuelMaxLtr: %s' % physical)
    if pct is not None:
        lines.append(' DriverCarMaxFuelPct: %s' % pct)
    return bridge.parse_session_info('\n'.join(lines) + '\n')


cap = bridge.session_fuel_capacity_l
check('C1 物理100L・許可0.500 → 今回の上限50L', cap(info('100.000', '0.500')) == 50.0, cap(info('100.000', '0.500')))
check('C2 同じ車の別session（許可1.000）→ 100L', cap(info('100.000', '1.000')) == 100.0)
check('C3 百分率表記（50）も50L', cap(info('100.000', '50')) == 50.0, cap(info('100.000', '50')))
check('C4 実走ログの組（106L・0.5）→ 53L', cap(info('106.000', '0.500')) == 53.0)
for label, physical, pct in (('許可割合が無い', '100.000', None), ('割合0', '100.000', '0'), ('割合150', '100.000', '150'),
                             ('割合が数値でない', '100.000', 'x'), ('物理容量が無い', None, '0.500')):
    got = info(physical, pct)
    check('C5 %s → 未取得（物理容量で代用しない）' % label, cap(got) is None, cap(got))
check('C6 未取得でも物理容量は別項目で保持', info('100.000').get('physical_tank_capacity_l') == 100.0)
check('C7 session情報が無い／壊れている → 未取得', cap(None) is None and cap({}) is None and cap({'effective_fuel_capacity_l': True}) is None
      and cap({'effective_fuel_capacity_l': -1}) is None)
source = open(bridge.__file__, encoding='utf-8').read()
check('C8 本番の取込みは許可容量の関数を通り、切断で前の値を捨てる',
      'session_effective_fuel_capacity_l = session_fuel_capacity_l(info)' in source
      and not re.search(r"session_effective_fuel_capacity_l = info\.get", source)
      and source.count('session_effective_fuel_capacity_l = None') >= 2)


def plans(capacity):
    return strategy_options.build_initial_plans(
        snapshot_id='s', fuel_level_l=30.0, avg_fuel_per_lap_l=3.0, current_lap=5, clean_laps_sampled=5,
        crossings_to_finish=25, reserve_l=1.0, effective_capacity_l=capacity)


half, full, unknown = plans(50.0), plans(100.0), plans(None)
check('C9 上限50Lと100Lでウィンドウが変わる（50Lは早い周では積み切れない）',
      half.get('fuel_window_open_in_laps') is not None and full.get('fuel_window_open_in_laps') is not None
      and half['fuel_window_open_in_laps'] > full['fuel_window_open_in_laps'] and half.get('capacity_verified') is True,
      (half.get('fuel_window_open_in_laps'), full.get('fuel_window_open_in_laps'), half.get('reason')))
check('C10 上限が未取得：ウィンドウは判定しない（即時に開いた扱いにしない）・容量未確認を明示',
      unknown.get('fuel_window_open_in_laps') is None and unknown.get('capacity_verified') is False
      and (unknown.get('plan_b') or {}).get('fuel_window_open') is False
      and (unknown.get('plan_b') or {}).get('reason') == 'capacity_unverified', unknown.get('plan_b'))
check('C11 未取得の停止案は確定にしない：届く最後の停止周は参考に残し、給油量・設定値は出さない',
      (unknown.get('plan_a') or {}).get('target_lap') == (full.get('plan_a') or {}).get('target_lap')
      and (unknown.get('plan_a') or {}).get('available') is False and unknown.get('available') is False
      and (unknown.get('plan_a') or {}).get('reason') == 'capacity_unverified'
      and 'set_fuel_l' not in unknown['plan_a'] and 'add_fuel_l' not in unknown['plan_a'], unknown.get('plan_a'))
over = strategy_options.build_initial_plans(snapshot_id='s', current_lap=3, fuel_level_l=14.0, avg_fuel_per_lap_l=3.8, clean_laps_sampled=5,
                                            crossings_to_finish=34, reserve_l=0.5, effective_capacity_l=None, lap_dist_pct=0.2)
check('C11b 検査の反例（燃料14L・3.8L/周・通過34）：未取得で115Lの設定を案内しない',
      over.get('available') is False and not any((over.get(k) or {}).get('set_fuel_l') for k in ('plan_a', 'plan_b', 'plan_c')), over.get('plan_a'))
check('C11c 設定値：上限が分かれば上限内、分からなければ None（量を作らない）',
      bridge.refuel_setting_l(114.9, 100) == 100 and bridge.refuel_setting_l(12.2, 50) == 13 and bridge.refuel_setting_l(114.9, None) is None)
check('C12 上限を超える停止量の案は作らない',
      plans(20.0).get('plan_a', {}).get('available') is False
      and plans(20.0).get('plan_a', {}).get('reason') == 'effective_capacity_insufficient', plans(20.0).get('plan_a'))
b_unknown = strategy_options.decide_plan_b(unknown, relative_pace_advantage_s=1.0, rejoin_clear=True)
check('C13 未取得の時はペース・復帰が良くてもPlan Bを提案しない', b_unknown.get('available') is False, b_unknown)
post = fuel_strategy.project_post_stop_fuel_to_finish(900.0, 60.0, 90.0, 30.0, 3.0, None)
check('C14 未取得の時は停止後の完走を判定しない', post.get('available') is False, post)
fixed = fixed_target_authority.build_inputs(
    race_instance_id='r', session_num=1, source_frame_sequence=1, session_time_s=1.0, current_lap=5, total_laps=25,
    lap_dist_pct=0.5, fuel_level_l=30.0, avg_fuel_per_lap_l=3.0, clean_laps_sampled=5, effective_capacity_l=None,
    driver_pit_sequence=0, is_lap_race=True, reserve_l=1.0, multi_stop=None)
check('C15 未取得の時はBOXの根拠（給油設定の上限）を作らない',
      fixed.get('max_set_fuel_l') is None and fixed.get('multi_stop') is None, (fixed.get('max_set_fuel_l'), fixed.get('multi_stop')))

print('\n=== b314 fuel capacity: %d passed, %d failed ===' % (passed, failed))
raise SystemExit(1 if failed else 0)
