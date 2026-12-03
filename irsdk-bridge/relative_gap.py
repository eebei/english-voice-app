"""Build 315：コース上の相対秒差（前後の車）。決定論のみ。SDKにもI/Oにも依存しない。

SDKには画面のRelative欄の値そのものは無い。使うのはSDKの `CarIdxEstTime`（その車がいまの位置へ
着くまでの推定時間・自分のクラスの基準）と `CarClassEstLapTime`。前の車の時間を後ろの車のクラス
基準へそろえて引く（公開の相対表示 irDashies の方式を参照）。**画面のブラックボックスと同じ値になる
ことは、実機で同時刻に照合するまで確認されていない。**
符号は gap_authority と同じ：負＝相手が前、正＝相手が後ろ。
"""

SIDE_BY_SIDE_TOLERANCE_S = 0.5   # クラス基準の違いで、並走の差がわずかに逆符号になる分は0にする
MIN_CLASS_LAP_S, MAX_CLASS_LAP_S = 20.0, 600.0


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
