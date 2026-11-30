#!/usr/bin/env python3
"""R-B314-15：実 bridge.poll_iracing()（replay_harness）に、燃料が足りないまま走り続けるフレームを流し、送信を書き出す。
Node側の通し検査（tests-b314-fuel-stop-notice.js）が、そのまま実rendererへ渡す。数値は検査用の合成入力。
  python3 tools/b314-fuel-notice-replay.py <missing|known|enough|held> <out.json>
missing: 許可割合(DriverCarMaxFuelPct)が無い ／ known: 許可100% ／ enough: 許可割合が無く、燃料はゴールまで足りる ／ held: missing と同じで黒旗が出たまま（実行の保留理由あり）
"""
import json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'irsdk-bridge'))
import replay_harness as rh
import tests_wo001_road_atlanta_fixture as fx

PCT_LINE = ' DriverCarMaxFuelPct: 1.000\n'


def main():
    scenario, out = sys.argv[1], sys.argv[2]
    info = fx.ROAD_ATLANTA_SESSION_INFO
    assert PCT_LINE in info
    if scenario in ('missing', 'enough', 'held'):
        info = info.replace(PCT_LINE, '')
    # 40L・2.9L/周・25周（入庫しない）。enough は同じ消費で、残り周回に足りる量から始める。
    start = 80.0 if scenario == 'enough' else 40.0
    frames, fuel, t, lap = fx.clean_laps(13, start_fuel=start)
    for i, pct in enumerate((0.2, 0.4, 0.6)):   # 14周目：燃料が尽きる手前まで
        frames.append(rh.make_frame(SessionTime=t, Lap=lap, FuelLevel=fuel - 0.5 * (i + 1), LapDistPct=pct,
                                    SessionLapsRemain=fx.LAPS_TOTAL - lap, SessionLapsTotal=fx.LAPS_TOTAL,
                                    LapLastLapTime=fx.LAP_S))
        t += 1.0
    if scenario == 'held':
        for frame in frames:
            frame['SessionFlags'] = fx.BLACK_FLAG_BIT
    result = rh.replay(frames, session_info=info)
    with open(out, 'w', encoding='utf-8') as f:
        json.dump(result.broadcasts, f, ensure_ascii=False)


if __name__ == '__main__':
    main()
