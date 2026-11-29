#!/usr/bin/env python3
"""B314 監督 2026-11-29：提案コードの反例を、独立に手計算した期待値で既存の正本（final_lap.py）へ当てる。

提案コードは製品へ取り込んでいない。ここは既存の計算が同じ誤りを持たないことの確認。
首位交代は扱わない（各評価時点の首位が最後まで首位という仮定）。
"""
import final_lap as F

passed = failed = 0


def check(name, ok, detail=None):
    global passed, failed
    print(('✅ ' if ok else '❌ ') + name + ('' if ok else ' -> ' + repr(detail)))
    passed += ok
    failed += not ok


def timed(remain, pace=90.0, driver_dist=0.0, leader_dist=0.0, state=F.RACING, leader=True):
    return F.evaluate_final_lap_for_driver(driver_dist, leader_dist, pace, pace, remain, None, True, state, False, leader, 5, 5, False, False)


a, b = timed(899.0), timed(901.0)
check('K1 残り899秒・90秒ラップ → 10回（900秒の通過）／901秒 → 11回（990秒）',
      (a['estimated_crossings_to_finish'], a['leader_time_to_checkered_s']) == (10, 900.0)
      and (b['estimated_crossings_to_finish'], b['leader_time_to_checkered_s']) == (11, 990.0), (a, b))
c = timed(90.02)
check('K2 残り90.02秒・次のライン90秒 → 誤差で短い側へ確定せず、次の180秒の通過',
      (c['estimated_crossings_to_finish'], c['leader_time_to_checkered_s']) == (2, 180.0), c)
d, e = timed(2100.0, 90.5), timed(2100.0, 91.3)
check('K3 35分・90.5秒 → 24回（2172秒）／91.3秒でも中心24回', d['estimated_crossings_to_finish'] == 24
      and abs(d['leader_time_to_checkered_s'] - 2172.0) < 1e-6 and e['estimated_crossings_to_finish'] == 24, (d, e))
done = [timed(10.0, state=s) for s in (F.CHECKER_OUT, F.PLAYER_FINISHED, F.DEBRIEF)]
check('K4 チェッカー後・本人finish・振り返りでは周回を作らない', all(x['estimated_crossings_to_finish'] is None for x in done), done)
def laps(current, leader):
    return F.evaluate_lap_race_finish(total_laps=25, current_lap=current, own_lap_dist_pct=0.2, own_pace_s=90.0, leader_lap=leader,
                                      leader_lap_dist_pct=0.1, leader_pace_s=90.0, is_driver_overall_leader=False)


g, h = laps(24, 26), laps(5, 6)
check('K5 周回レース：首位が全周を終えたら次のライン1回', g['crossings'] == g['crossings_upper'] == 1, g)
check('K6 周回レース：感度の幅を時間制の式で作らない（残り時間を使わず、25−5＋1＝21が上限）', h['crossings'] == h['crossings_upper'] == 21, h)

print('\n=== b314 finish counterexamples: %d passed, %d failed ===' % (passed, failed))
raise SystemExit(1 if failed else 0)
