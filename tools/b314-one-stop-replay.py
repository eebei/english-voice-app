#!/usr/bin/env python3
"""R-B314-16：実 bridge.poll_iracing()（replay_harness）に、周内で燃料が連続して減る合成走行を流し、送信を書き出す。
Node側の通し検査（tests-b314-one-stop-capacity.js）が、そのまま実rendererへ渡す。数値は検査用の合成入力。
  python3 tools/b314-one-stop-replay.py <case> <out.json>
入力は検査Claude 2026-12-01 の表と同じ（許可割合100%・60L・周108秒）。lap=周回制の周数、timed=時間制の秒。
"""
import json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'irsdk-bridge'))
import replay_harness as rh
import tests_wo001_road_atlanta_fixture as fx

CASES = {
    # 1回の停止で届く（R-B314-16の受入の6入力）
    'G330L36': dict(start=60.0, burn=3.3, laps=36), 'G330T3695': dict(start=60.0, burn=3.3, timed=3695.0),
    'ST_18_P': dict(start=18.0, burn=2.9, timed=2640.0), 'ST_20_P': dict(start=20.0, burn=2.9, timed=2640.0),
    'FL40': dict(start=60.0, burn=2.9, laps=40), 'FT4150': dict(start=60.0, burn=2.9, timed=4150.0),
    # 基準案より前にも入れる周がある（比較の文の確認用）
    'WINDOW': dict(start=60.0, burn=2.65, laps=40),
    # 1回の停止では本当に入らない（確定案にしない。案内の不足は315課題）
    'FL41': dict(start=60.0, burn=2.9, laps=41), 'FT4250': dict(start=60.0, burn=2.9, timed=4250.0),
}
LEADER_LAP_S = 107.0


def frames_for(case):
    start, burn, timed, total = case['start'], case['burn'], case.get('timed'), case.get('laps')
    info = fx.ROAD_ATLANTA_SESSION_INFO
    if timed:
        info = info.replace('SessionLaps: 25', 'SessionLaps: unlimited').replace('SessionTime: unlimited', 'SessionTime: %.4f sec' % timed)
    else:
        info = info.replace('SessionLaps: 25', 'SessionLaps: %d' % total)
    frames = []

    def add(lap, pct, line=False):
        driven = (lap - 1) + pct
        t = 100.0 + driven * fx.LAP_S + (0.001 if line else 0)
        kw = dict(SessionTime=t, Lap=lap, LapDistPct=pct, FuelLevel=max(0.0, start - burn * driven),
                  LapLastLapTime=fx.LAP_S + lap * 0.01 if lap > 1 else 0.0)
        if timed:
            pos = (t - 100.0) / LEADER_LAP_S + 0.2
            leader_lap = int(pos) + 1
            kw.update(SessionTimeRemain=max(0.0, timed - (t - 100.0)), SessionLapsTotal=32767, SessionLapsRemain=32767,
                      CarIdxLapDistPct=[pct, pos % 1.0, 0.05], CarIdxLap=[lap, leader_lap, lap],
                      CarIdxLastLapTime=[fx.LAP_S, LEADER_LAP_S + (leader_lap % 5) * 0.01, 109.0])
        else:
            kw.update(SessionLapsRemain=total - lap, SessionLapsTotal=total)
        frames.append(rh.make_frame(**kw))

    # 停止せずに走り続け、燃料が尽きる手前まで。
    lap = 1
    last_lap = total if not timed else int(timed / fx.LAP_S) + 2
    while lap <= last_lap and start - burn * (lap - 1) > 0.15:
        for i in range(10):
            pct = (i + 0.5) / 10
            if start - burn * ((lap - 1) + pct) <= 0.05:
                break
            add(lap, pct)
        else:
            if start - burn * lap > 0.05:
                add(lap + 1, 0.01, line=True)
        lap += 1
    return frames, info


def main():
    name, out = sys.argv[1], sys.argv[2]
    frames, info = frames_for(CASES[name])
    result = rh.replay(frames, session_info=info)
    assert not result.logs_containing('Traceback'), result.logs_containing('Traceback')[:2]
    with open(out, 'w', encoding='utf-8') as f:
        json.dump(result.broadcasts, f, ensure_ascii=False)


if __name__ == '__main__':
    main()
