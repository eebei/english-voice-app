"""Build 315：コース上の相対秒差（前後の車）。決定論のみ。SDKにもI/Oにも依存しない。

SDKには画面のRelative欄の値そのものは無い。使うのはSDKの `CarIdxEstTime`（その車がいまの位置へ
着くまでの推定時間・自分のクラスの基準）と `CarClassEstLapTime`。前の車の時間を後ろの車のクラス
基準へそろえて引く（公開の相対表示 irDashies の方式を参照）。**画面のブラックボックスと同じ値になる
ことは、実機で同時刻に照合するまで確認されていない。**
符号は gap_authority と同じ：負＝相手が前、正＝相手が後ろ。
"""

SIDE_BY_SIDE_TOLERANCE_S = 0.5   # クラス基準の違いで、並走の差がわずかに逆符号になる分は0にする
MIN_CLASS_LAP_S, MAX_CLASS_LAP_S = 20.0, 600.0
LAP_TIMER_SETTLE_S = 11.0
LAP_TIMER_EXPIRY_S = 13.0


def _num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value


def _at(values, index):
    if values is None or not isinstance(index, int) or index < 0:
        return None
    try:
        value = values[index]
    except (IndexError, KeyError, TypeError):
        return None
    return value if _num(value) else None


def relative_gap_s(player_idx, other_idx, est_times, lap_dist_pct, class_est_lap_s):
    """player から見た other の秒差。値が揃わない・矛盾する時は None（距離からの推定で埋めない）。"""
    player_pct, other_pct = _at(lap_dist_pct, player_idx), _at(lap_dist_pct, other_idx)
    player_est, other_est = _at(est_times, player_idx), _at(est_times, other_idx)
    player_lap, other_lap = _at(class_est_lap_s, player_idx), _at(class_est_lap_s, other_idx)
    if None in (player_pct, other_pct, player_est, other_est, player_lap, other_lap):
        return None
    if player_pct < 0 or other_pct < 0 or player_est < 0 or other_est < 0:
        return None
    if not all(MIN_CLASS_LAP_S <= lap <= MAX_CLASS_LAP_S for lap in (player_lap, other_lap)):
        return None
    distance = (other_pct - player_pct) % 1.0        # other がどれだけ先か（周）
    other_ahead = distance <= 0.5
    ahead_est, ahead_lap = (other_est, other_lap) if other_ahead else (player_est, player_lap)
    behind_est, behind_lap = (player_est, player_lap) if other_ahead else (other_est, other_lap)
    delta = ahead_est * (behind_lap / ahead_lap) - behind_est
    if delta < -behind_lap / 2.0:                    # S/F をまたいでいる
        delta += behind_lap
    elif delta > behind_lap / 2.0:
        delta -= behind_lap
    if delta < 0:
        if delta < -SIDE_BY_SIDE_TOLERANCE_S:
            return None                              # 位置の前後と時間の前後が矛盾する
        delta = 0.0
    return round(-delta if other_ahead else delta, 2)


def observe_lap_anchor(prior, *, scope, now_s, own_pct, own_lap, own_record, own_ok, own_position, competitors):
    """Collect same-point observations at poll speed, separately from live publish cadence."""
    if not scope or not _num(own_position) or own_position < 1 or not _num(now_s) or not _num(own_pct) or not 0 <= own_pct < 1 or type(own_lap) is not int:
        return None
    continuous = prior and prior['scope'] == scope and 0 < now_s - prior['time'] <= 1.5
    crossed = (continuous and prior['lap'] == own_lap and prior['pct'] < .5 <= own_pct
               and own_pct - prior['pct'] <= .025)
    cars = {}
    for car in competitors:
        idx, number, lap = car['car_idx'], car['car_number'], car['pace_completed_lap']
        rel = car['progress_delta']
        if not number or type(lap) is not int or not _num(rel):
            continue
        old = prior['cars'].get(idx) if continuous else None
        same = old and old['carNumber'] == number
        direction = 'behind' if car['class_pos'] > own_position else 'ahead'
        on_track = car['track_surface'] == 3 and car['on_pit'] is False
        pct = (own_pct - rel) % 1
        # The SDK publishes position, its completed-lap counter and last-lap
        # duration independently. Pair a crossing to exactly one increment,
        # by identity and a bounded time window, before verifying the duration.
        continuous_track = same and old['on_track'] and on_track and old['lap'] <= lap <= old['lap']+1
        line = continuous_track and old['pct'] >= .95 and pct <= .05
        counter = old['counter'] if continuous_track else None
        if counter and now_s-counter[1] > 1.5:
            counter = None
        if continuous_track and old['lap'] + 1 == lap:
            counter = (lap, now_s)
        pending = old['pending'] if continuous_track else None
        completed = old['completed'] if continuous_track else None
        start_s = old['start_s'] if continuous_track else None
        start_bracket = old['start_bracket'] if continuous_track else None
        if line:
            step = 1+pct-old['pct']
            crossed_at = now_s-(now_s-prior['time'])*pct/step if step > 0 else now_s
            period = crossed_at-start_s if start_s is not None else None
            error = max(period-(prior['time']-start_bracket[1]),
                        now_s-start_bracket[0]-period) if start_bracket else None
            pending = {'crossed_at': crossed_at, 'period': period, 'error': error,
                       'lap': None, 'before_line_timer': old['lap_timer']}
            start_s = crossed_at
            start_bracket = (prior['time'], now_s)
        if pending and counter and pending['lap'] is None and abs(counter[1]-pending['crossed_at']) <= 1.5:
            pending = {**pending, 'lap': counter[0]}
            counter = None
        lap_s = car['last_lap_s']
        if pending and pending['lap'] == lap and pending['period'] is not None:
            elapsed = now_s-pending['crossed_at']
            if (elapsed >= LAP_TIMER_SETTLE_S and _num(lap_s)
                    and lap_s != pending['before_line_timer'] and abs(lap_s-pending['period']) <= .45):
                completed = (lap, lap_s, 0)
                pending = None
            elif (elapsed >= LAP_TIMER_EXPIRY_S and _num(lap_s) and
                    abs(lap_s-pending['period']) <= .08):
                # Equal readings carry no lap ID. Use the ID-bound crossing
                # interval and carry its uncertainty into the pace decision.
                completed = (lap, pending['period'], max(.08, pending['error']))
                pending = None
        if pending and now_s-pending['crossed_at'] > LAP_TIMER_EXPIRY_S:
            pending = None
        rows = old['rows'] if same and old['direction'] == direction and on_track else []
        signed = car['rel_gap_s']
        gap = (signed if direction == 'behind' else -signed) if _num(signed) else None
        same_contest = own_lap == lap and abs(rel) < .5 and (
            0 < rel <= own_pct if direction == 'behind' else rel < 0 and own_pct - rel < 1)
        anchor = old['anchor'] if same and old['direction'] == direction else None
        if not own_ok or not on_track or (anchor and (
                not anchor['lap'] <= own_lap <= anchor['lap']+1
                or not anchor['lap'] <= lap <= anchor['lap']+1
                or now_s-anchor['atSessionS'] > LAP_TIMER_EXPIRY_S)):
            anchor = None
        if (not anchor and crossed and same_contest and own_ok and on_track and gap is not None and gap > 0
                and (not rows or rows[-1]['lap'] < lap)):
            anchor = {
                'scope': scope, 'atSessionS': now_s, 'pointId': 'player_midlap',
                'gapSource': 'physical_traffic_gap', 'carIdx': idx, 'carNumber': number,
                'direction': direction, 'lap': lap, 'comparable': True, 'gapS': gap,
            }
        if anchor and own_record and own_record.get('completed_lap') == anchor['lap']:
            if own_record.get('strict_clean') is not True:
                anchor = None
            else:
                anchor = {**anchor, 'ownLapS': own_record['time']}
        if anchor and 'ownLapS' in anchor and completed and completed[0] == anchor['lap']:
            rows = (rows + [{**anchor, 'rivalLapS': completed[1], 'rivalLapUncertaintyS': completed[2]}])[-3:]
            anchor = None
        widening_since = None
        if rows and same_contest and on_track and gap is not None and gap-rows[-1]['gapS'] > .15:
            widening_since = old.get('widening_since') if same else None
            if widening_since is None:
                widening_since = now_s
        cars[idx] = {
            'widening_since': widening_since,
            'widening': widening_since is not None and now_s-widening_since >= 3,
            'carNumber': number, 'direction': direction, 'rows': rows, 'lap': lap, 'pct': pct,
            'on_track': on_track, 'completed': completed, 'start_s': start_s, 'lap_timer': lap_s, 'start_bracket': start_bracket,
            'counter': counter, 'pending': pending, 'anchor': anchor,
        }
    return {'scope': scope, 'time': now_s, 'pct': own_pct, 'lap': own_lap, 'cars': cars}
