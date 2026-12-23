"""Exercise the poll-speed producer against known unwrapped timing traces."""
from bisect import bisect_right

from relative_gap import observe_lap_anchor


def sampled(own_time, rival_time, offset, *, pit_lap=None, new_number_lap=None,
            counter_delay=0, timer_delay=0, period_variation=0, wrong_timer=0):
    periods = [rival_time + (period_variation if n % 2 else -period_variation) for n in range(32)]
    crossings = [offset]
    for period in periods:
        crossings.append(crossings[-1] + period)
    def completed(t):
        return max(0, bisect_right(crossings, t)-1)

    state = None
    for tick in range(1, 5200):
        now = tick / 10
        own_progress = now / own_time
        rival_lap = completed(now)
        other_progress = rival_lap + (now-crossings[rival_lap])/periods[rival_lap]
        own_lap = int(own_progress)
        counter = completed(now-counter_delay)
        timer_lap = completed(now-timer_delay)
        timer = (periods[timer_lap-1] + wrong_timer) if timer_lap else None
        pct = own_progress % 1
        last_own = {'completed_lap': own_lap, 'strict_clean': True, 'time': own_time}
        rival = {'car_idx': 2, 'car_number': '15' if new_number_lap is None or rival_lap < new_number_lap else '88',
                 'pace_completed_lap': counter, 'progress_delta': own_progress - other_progress,
                 'rel_gap_s': offset + (rival_time - own_time) * own_progress,
                 'class_pos': 6, 'track_surface': 3, 'on_pit': pit_lap == rival_lap, 'last_lap_s': timer}
        state = observe_lap_anchor(
            state, scope=('race', 'epoch', 2, 0), now_s=now, own_pct=pct, own_lap=own_lap,
            own_record=last_own, own_ok=True, own_position=5, competitors=[rival])
    return state['cars'][2]


def test():
    closing = sampled(107, 106.3, 10)['rows']
    assert [row['lap'] for row in closing] == [2, 3, 4], closing
    assert all(row['ownLapS'] == 107 and abs(row['rivalLapS'] - 106.3) < .001 for row in closing)
    assert closing[0]['gapS'] - closing[-1]['gapS'] > 1.3
    assert all(abs((row['atSessionS'] / 107) % 1 - .5) < .001 for row in closing)
    expanding = sampled(107, 108.1, 6)
    assert expanding['rows'][-1]['gapS'] > expanding['rows'][0]['gapS']
    assert expanding['widening'] is True
    assert len(sampled(107, 106.3, 10, pit_lap=3)['rows']) < 3
    assert len(sampled(107, 106.3, 10, new_number_lap=3)['rows']) < 3
    for delay in [-.5,-.3,-.1,.1,.3,.5]:
        varied = sampled(107,106.3,10,counter_delay=delay,timer_delay=3,period_variation=1.2)['rows']
        assert [row['lap'] for row in varied]==[2,3,4], (delay,varied)
        assert [round(row['rivalLapS'],1) for row in varied]==[107.5,105.1,107.5], varied
    assert sampled(107,106.3,10,counter_delay=2)['rows']==[]
    assert sampled(107,106.3,10,wrong_timer=1.2)['rows']==[]
    # A genuinely different previous lap is close enough to pass the
    # crossing-duration check prematurely, so every paired value matters.
    for timer_delay in [0.3, 0.5, 3, 4.9, 6, 6.9, 7, 8, 9, 10]:
        small = sampled(107,106.3,10,period_variation=.17,timer_delay=timer_delay)['rows']
        assert [row['lap'] for row in small]==[2,3,4], (timer_delay,small)
        assert [round(row['rivalLapS'],2) for row in small]==[106.47,106.13,106.47], small
        repeated = sampled(107,106.3,10,timer_delay=timer_delay)['rows']
        assert [round(row['rivalLapS'],3) for row in repeated]==[106.3]*3, repeated
    for period, offset, gain in [(25,9,.5),(30,12,.6),(60,25,.6)]:
        rows = sampled(period,period-gain,offset,timer_delay=10)['rows']
        assert len(rows)==3 and rows[2]['lap']==rows[0]['lap']+2, rows
        assert all(abs((row['atSessionS']/period) % 1 - .5)<.005 for row in rows), rows
        assert all(abs(row['rivalLapS']-(period-gain)) < .001 for row in rows), rows
    print('✅ poll anchor: crossing tolerance, completed laps, closing/opening, pit and reused CarIdx')


if __name__ == '__main__':
    test()
