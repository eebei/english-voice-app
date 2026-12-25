"""Bridge-owned observed pit-loss calibration."""
import hashlib
import json
import os
import statistics
from datetime import datetime, timezone

CALCULATOR_VERSION = 1
SERVICE_PROFILE_VERSION = 1
MAX_SAMPLES = 40


def _num(value):
    try:
        value = float(value)
        return value if value == value else None
    except (TypeError, ValueError):
        return None


def _median(values):
    values = [_num(v) for v in values]
    values = [v for v in values if v is not None]
    return round(statistics.median(values), 3) if values else None


def _quartile(values, fraction):
    values = sorted(v for v in (_num(x) for x in values) if v is not None)
    if not values:
        return None
    if len(values) == 1:
        return round(values[0], 3)
    pos = (len(values) - 1) * fraction
    lo = int(pos)
    hi = min(lo + 1, len(values) - 1)
    return round(values[lo] + (values[hi] - values[lo]) * (pos - lo), 3)


def fuel_only_exclusion(sample):
    """給油のみの適格な実測でなければ理由を返す。タイヤ・修理・ペナルティ・未確認を混ぜない。"""
    if sample.get("invalidated"):
        return "invalidated"
    if sample.get("classification") in ("repair", "long_stop", "drive_through",
                                        "fuel_delta_unknown_reference"):
        return str(sample.get("classification"))
    if (_num(sample.get("repair_s")) or 0.0) > 0.5:
        return "repair"
    if sample.get("black_flag") is True:
        return "penalty"
    if sample.get("tire_service") == "changed":
        return "tyre_service"
    if sample.get("tire_service") != "none":
        return "tyre_service_unverified"
    litres, stall_s = _num(sample.get("fuel_added_l")), _num(sample.get("stall_s"))
    if litres is None or litres < 0.2 or stall_s is None or stall_s < 1.0:
        return "no_fuel_stall_measurement"
    return None


def _lane_transit_samples(record, normal_median):
    """入口→出口の実測から、通常走行の同区間と「その回の停止時間」を引いたレーン走行ぶん。

    停止時間は回ごとに引くので、今回の停止を足す時に前回の停止を二重に数えない。
    """
    if normal_median is None:
        return []
    out = []
    for sample in (record or {}).get("pit_samples", []):
        lane, stall_s = _num(sample.get("lane_total_s")), _num(sample.get("stall_s"))
        if (lane is None or stall_s is None or fuel_only_exclusion(sample) is not None):
            continue
        out.append((sample, round(lane - normal_median - stall_s, 3)))
    return out


def _spread(values):
    return {"n": len(values), "median": _median(values),
            "q1": _quartile(values, 0.25), "q3": _quartile(values, 0.75)}


def pit_model(record, cust_id=None):
    """戦略比較が使う実測モデル。stage: none / service_only / full。"""
    record = record or {}
    eligible = [s for s in record.get("pit_samples", []) if fuel_only_exclusion(s) is None]
    excluded = {}
    for sample in record.get("pit_samples", []):
        reason = fuel_only_exclusion(sample)
        if reason:
            excluded[reason] = excluded.get(reason, 0) + 1
    normal_median = _median(
        s.get("normal_segment_s") for s in record.get("normal_samples", []))
    normal_count = len(record.get("normal_samples", []))
    transit = [value for _, value in _lane_transit_samples(record, normal_median)]
    service = _fuel_service_summary(record)
    stage = "none"
    if eligible:
        stage = "service_only"
    if service.get("available") and transit and normal_count >= 3:
        stage = "full"
    scored = [s.get("prediction") for s in eligible if isinstance(s.get("prediction"), dict)]
    stall_errors = [p["stall_error_s"] for p in scored if _num(p.get("stall_error_s")) is not None]
    loss_errors = [p["loss_error_s"] for p in scored if _num(p.get("loss_error_s")) is not None]
    revision_source = json.dumps(
        [[s.get("sample_id"), s.get("lane_total_s"), s.get("stall_s"), s.get("fuel_added_l")]
         for s in eligible] + [normal_median], sort_keys=True)
    last = eligible[-1] if eligible else None
    return {
        "stage": stage,
        "revision": hashlib.sha1(revision_source.encode("utf-8")).hexdigest()[:12],
        "fuel_only_sample_count": len(eligible),
        "excluded_reasons": excluded,
        "normal_sample_count": normal_count,
        "normal_segment_s": normal_median,
        "lane_transit_s": _spread(transit) if transit else None,
        "fuel_service": service,
        "last_fuel_only": None if last is None else {
            key: last.get(key) for key in
            ("sample_id", "fuel_added_l", "stall_s", "lane_total_s", "race_instance_id",
             "session_num", "decision_id", "timestamp")},
        "samples": [{"sample_id": s.get("sample_id"), "race_instance_id": s.get("race_instance_id"),
                     "session_num": s.get("session_num"), "decision_id": s.get("decision_id"),
                     "timestamp": s.get("timestamp")} for s in eligible[-8:]],
        "prediction_error": {
            "stall_s": _spread(stall_errors) if stall_errors else None,
            "loss_s": _spread(loss_errors) if loss_errors else None,
        },
        "compare_outcomes": [o for o in record.get("compare_outcomes", [])
                             if type(cust_id) is int and cust_id > 0
                             and type(o.get("cust_id")) is int and o["cust_id"] == cust_id
                             and not o.get("invalidated")][-3:],
    }


def _predict_stop(record, sample):
    """このピットを加える前のモデルで予測し、実測との差を残す（次の比較の幅に使う）。"""
    if fuel_only_exclusion(sample) is not None:
        return None
    model = pit_model(record)
    service = model["fuel_service"]
    if not service.get("available"):
        return None
    stall = service["fixed_stall_s"] + service["fuel_rate_s_per_l"] * float(sample["fuel_added_l"])
    result = {"basis_revision": model["revision"], "predicted_stall_s": round(stall, 3),
              "actual_stall_s": sample.get("stall_s"),
              "stall_error_s": round(float(sample["stall_s"]) - stall, 3),
              "predicted_loss_s": None, "actual_loss_s": None, "loss_error_s": None}
    if model["stage"] == "full":
        loss = model["lane_transit_s"]["median"] + stall
        actual = float(sample["lane_total_s"]) - model["normal_segment_s"]
        result.update({"predicted_loss_s": round(loss, 3), "actual_loss_s": round(actual, 3),
                       "loss_error_s": round(actual - loss, 3)})
    return result


def _rescore_predictions(record):
    """訂正の後、残った記録の予測誤差を、外した記録を含まないモデルで採点し直す。"""
    earlier = []
    for sample in record.get("pit_samples", []):
        if sample.get("invalidated"):
            sample["prediction"] = None
            continue
        sample["prediction"] = _predict_stop(
            {"pit_samples": earlier, "normal_samples": record.get("normal_samples", [])}, sample)
        earlier.append(sample)


def _fuel_service_summary(record):
    """Estimate stationary fuel-service time without assuming tyre status.

    The driver-facing pit loss is IN limit line -> OUT limit line.  Fuel flow
    itself happens while stationary, therefore this diagnostic fit uses
    ``stall_s``.  It is not strategy authority until tyre-service telemetry is
    explicitly verified.
    """
    samples = [(_num(s.get("fuel_added_l")), _num(s.get("stall_s")))
               for s in (record or {}).get("pit_samples", [])
               if fuel_only_exclusion(s) is None]
    if len(samples) < 2:
        return {
            "available": False,
            "sample_count": len(samples),
            "required_sample_count": 2,
            "remaining_sample_count": max(0, 2 - len(samples)),
            "reason": "insufficient_fuel_service_samples",
        }

    mean_l = sum(litres for litres, _ in samples) / len(samples)
    mean_s = sum(stall_s for _, stall_s in samples) / len(samples)
    denominator = sum((litres - mean_l) ** 2 for litres, _ in samples)
    if denominator <= 0.0001:
        return {
            "available": False,
            "sample_count": len(samples),
            "required_sample_count": 2,
            "remaining_sample_count": 0,
            "reason": "fuel_amounts_not_varied",
        }
    rate = sum((litres - mean_l) * (stall_s - mean_s)
               for litres, stall_s in samples) / denominator
    fixed_s = mean_s - rate * mean_l
    # A negative or implausibly high coefficient signals another unobserved
    # service (normally tyres).  Retain the samples but never invent a number.
    if rate <= 0.0 or rate > 5.0 or fixed_s < -1.0:
        return {
            "available": False,
            "sample_count": len(samples),
            "required_sample_count": 2,
            "remaining_sample_count": 0,
            "reason": "service_mix_not_clean",
        }
    residuals = [abs(stall_s - (fixed_s + rate * litres))
                 for litres, stall_s in samples]
    return {
        "available": True,
        "sample_count": len(samples),
        "fuel_rate_s_per_l": round(rate, 3),
        "fixed_stall_s": round(max(0.0, fixed_s), 3),
        "median_abs_error_s": _median(residuals),
        "service_mix": "fuel_only",
    }


def _pit_exclusion_reason(sample):
    """Return a stable reason for a pit sample not entering calibration."""
    if sample.get("invalidated"):
        return "invalidated"
    if sample.get("reference_only", False):
        return "reference_only"
    if sample.get("classification") != "calibration":
        return str(sample.get("classification") or "missing_classification")
    if sample.get("service_profile_version") != SERVICE_PROFILE_VERSION:
        return "service_profile_version_mismatch"
    return "unknown"


def crossed_forward(previous_pct, current_pct, target_pct, max_step=0.08):
    """Reject reverse movement/teleports; accept a forward crossing including S/F wrap."""
    previous_pct, current_pct, target_pct = (
        _num(previous_pct), _num(current_pct), _num(target_pct))
    if previous_pct is None or current_pct is None or target_pct is None:
        return False
    step = (current_pct - previous_pct) % 1.0
    target = (target_pct - previous_pct) % 1.0
    return 0.0 < step <= max_step and 0.0 < target <= step


def condition_key(track, car_model, caution_state="green"):
    return "|".join(str(x or "unknown").strip().lower()
                    for x in (track, car_model, caution_state))


def summarize_record(record, cust_id=None):
    record = record or {}
    pits = [s for s in record.get("pit_samples", [])
            if s.get("classification") == "calibration"
            and not s.get("invalidated")
            and not s.get("reference_only", False)
            and s.get("service_profile_version") == SERVICE_PROFILE_VERSION]
    normals = record.get("normal_samples", [])
    lane = [s.get("lane_total_s") for s in pits]
    normal = [s.get("normal_segment_s") for s in normals]
    normal_median = _median(normal)
    losses = ([round(float(v) - normal_median, 3) for v in lane
               if _num(v) is not None] if normal_median is not None else [])
    usable = min(len(pits), len(normals))
    outcomes = [o for o in record.get("forecast_outcomes", [])
                if _num(o.get("actual_class_position")) is not None
                and _num(o.get("likely_position")) is not None]
    errors = [round(float(o["actual_class_position"]) - float(o["likely_position"]), 3)
              for o in outcomes]
    # Three observed pit exits are the first point at which an empirical
    # correction is allowed to influence a forecast.  Before then we still
    # predict and score every stop, rather than hiding behind "not enough
    # data".  This is the Phase C learning contract.
    learning = {
        "outcome_count": len(errors),
        "required_outcome_count": 3,
        "bias_ready": len(errors) >= 3,
        "likely_bias_positions": _median(errors) if len(errors) >= 3 else None,
        "error_q1_positions": _quartile(errors, 0.25) if len(errors) >= 3 else None,
        "error_q3_positions": _quartile(errors, 0.75) if len(errors) >= 3 else None,
    }
    excluded = [s for s in record.get("pit_samples", []) if s not in pits]
    excluded_reasons = {}
    for sample in excluded:
        reason = _pit_exclusion_reason(sample)
        excluded_reasons[reason] = excluded_reasons.get(reason, 0) + 1
    return {
        "pit_sample_count": len(pits),
        "excluded_pit_sample_count": max(
            0, len(record.get("pit_samples", [])) - len(pits)),
        "excluded_pit_sample_reasons": excluded_reasons,
        "normal_sample_count": len(normals),
        "usable_sample_count": usable,
        "confidence": "medium" if usable >= 3 else "low",
        "prediction_ready": usable >= 3,
        "lane_total_median_s": _median(lane),
        # The driver-facing Phase C calculation must use the directly
        # observed IN-limit-line -> OUT-limit-line time.  ``observed_loss``
        # is a diagnostic comparison against a moving on-track baseline and
        # must never become the source of a radio prediction.
        "lane_total_q1_s": _quartile(lane, 0.25),
        "lane_total_q3_s": _quartile(lane, 0.75),
        "normal_segment_median_s": normal_median,
        "observed_loss_median_s": _median(losses),
        "observed_loss_q1_s": _quartile(losses, 0.25),
        "observed_loss_q3_s": _quartile(losses, 0.75),
        "fuel_service": _fuel_service_summary(record),
        "pit_model": pit_model(record, cust_id),
        "forecast_learning": learning,
        "calculator_version": CALCULATOR_VERSION,
    }


def _reconcile_observed_losses(record):
    """Attach the current same-segment baseline without inventing one early."""
    normal_median = _median(
        s.get("normal_segment_s") for s in record.get("normal_samples", []))
    for sample in record.get("pit_samples", []):
        if (sample.get("classification") != "calibration"
                or sample.get("reference_only", False)
                or sample.get("service_profile_version")
                    != SERVICE_PROFILE_VERSION
                or normal_median is None):
            sample["normal_segment_s"] = None
            sample["observed_loss_s"] = None
            continue
        sample["normal_segment_s"] = normal_median
        sample["observed_loss_s"] = round(
            float(sample["lane_total_s"]) - normal_median, 3)


class PitLossCalibrator:
    def __init__(self, path):
        self.path = path
        self.data = {"version": CALCULATOR_VERSION, "conditions": {}}
        self._normal_start = None
        try:
            with open(path, "r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded.get("conditions"), dict):
                self.data = loaded
        except Exception:
            pass

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            temporary = self.path + ".tmp"
            with open(temporary, "w", encoding="utf-8") as handle:
                json.dump(self.data, handle, ensure_ascii=False, indent=2)
            os.replace(temporary, self.path)
            return True
        except Exception:
            # Telemetry and radio must keep running even if the local disk is
            # read-only/full. The in-memory sample remains usable this session.
            return False

    def reset_session(self):
        self._normal_start = None

    def get_summary(self, track, car_model, caution_state="green", *, cust_id=None):
        """Return the persisted condition summary plus learned coordinates."""
        record = self.data.get("conditions", {}).get(
            condition_key(track, car_model, caution_state))
        if not isinstance(record, dict):
            return None
        summary = summarize_record(record, cust_id)
        summary["pit_entry_pct"] = _num(record.get("pit_entry_pct"))
        summary["pit_exit_pct"] = _num(record.get("pit_exit_pct"))
        return summary

    def _record(self, track, car_model, caution):
        key = condition_key(track, car_model, caution)
        return self.data["conditions"].setdefault(key, {
            "track": track, "car_model": car_model, "caution_state": caution,
            "pit_entry_pct": None, "pit_exit_pct": None,
            "pit_samples": [], "normal_samples": [],
            "forecast_outcomes": [],
        })

    def record_forecast_outcome(self, track, car_model, caution_state, score):
        """Persist the prediction-vs-actual result for the next pit forecast.

        A forecast is allowed to be wrong; silently throwing that evidence
        away is not.  The correction only becomes active after three exits.
        """
        if not track or not car_model or not isinstance(score, dict):
            return None
        actual = _num(score.get("actual_class_position"))
        likely = _num(score.get("likely_position"))
        if actual is None or likely is None:
            return self.get_summary(track, car_model, caution_state or "unknown")
        record = self._record(track, car_model, caution_state or "unknown")
        record["forecast_outcomes"] = (record.get("forecast_outcomes", []) + [{
            "actual_class_position": int(actual),
            "likely_position": int(likely),
            "likely_error_positions": round(actual - likely, 3),
            "inside_best_worst": bool(score.get("inside_best_worst")),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "model_version": score.get("model_version"),
        }])[-MAX_SAMPLES:]
        self._save()
        return summarize_record(record)

    def add_pit_sample(self, sample):
        track, car = sample.get("track"), sample.get("car_model")
        caution = sample.get("caution_state") or "unknown"
        entry, exit_pct, lane = (_num(sample.get(k)) for k in
                                 ("pit_entry_pct", "pit_exit_pct", "lane_total_s"))
        if not track or not car or entry is None or exit_pct is None or not lane or not 5 < lane < 300:
            return None
        record = self._record(track, car, caution)
        record["pit_entry_pct"], record["pit_exit_pct"] = (
            round(entry % 1.0, 6), round(exit_pct % 1.0, 6))
        normalized = dict(sample)
        normalized.update({
            "pit_entry_pct": record["pit_entry_pct"],
            "pit_exit_pct": record["pit_exit_pct"],
            "lane_total_s": round(lane, 3),
            "timestamp": sample.get("timestamp") or datetime.now(timezone.utc).isoformat(),
            "calculator_version": CALCULATOR_VERSION,
            "service_profile_version": SERVICE_PROFILE_VERSION,
        })
        normalized["sample_id"] = sample.get("sample_id") or "|".join(str(x) for x in (
            sample.get("race_instance_id"), sample.get("session_num"),
            sample.get("driver_pit_sequence"), normalized["timestamp"]))
        normalized["prediction"] = _predict_stop(record, normalized)
        record["pit_samples"] = (record["pit_samples"] + [normalized])[-MAX_SAMPLES:]
        _reconcile_observed_losses(record)
        self._save()
        return summarize_record(record)

    def invalidate_sample(self, track, car_model, reason, sample_id=None):
        """Driverの訂正。指定の記録（省略時は直近の給油ピット）を比較から外す。消さずに理由を残す。

        直近の記録が既に外れている時は already を返し、さらに古い記録へは進まない（同じ訂正の言い直し）。
        """
        best = None
        for key, record in self.data.get("conditions", {}).items():
            if key.rsplit("|", 1)[0] + "|" != condition_key(track, car_model, "x").rsplit("|", 1)[0] + "|":
                continue
            for sample in record.get("pit_samples", []):
                if sample_id is not None and sample.get("sample_id") != sample_id:
                    continue
                if best is None or str(sample.get("timestamp")) >= str(best[1].get("timestamp")):
                    best = (record, sample)
        if best is None:
            return None
        record, sample = best
        if sample.get("invalidated"):
            return {"sample_id": sample.get("sample_id"), "already": True,
                    "summary": summarize_record(record)}
        sample["invalidated"] = str(reason or "driver_correction")
        _rescore_predictions(record)
        # この記録以後の比較結果は、外した記録を含むモデルで予測している。
        prefix = condition_key(track, car_model, "x").rsplit("|", 1)[0] + "|"
        for key, other in self.data.get("conditions", {}).items():   # 旗条件をまたいで保存された結果も対象
            if key.rsplit("|", 1)[0] + "|" != prefix:
                continue
            for outcome in other.get("compare_outcomes", []):
                if (outcome.get("sample_id") == sample.get("sample_id")
                        or str(outcome.get("timestamp")) >= str(sample.get("timestamp"))):
                    outcome["invalidated"] = True
        _reconcile_observed_losses(record)
        self._save()
        return {"sample_id": sample.get("sample_id"), "already": False,
                "summary": summarize_record(record)}

    def record_compare_outcome(self, track, car_model, caution_state, outcome, *, cust_id):
        """相手1台との前後の予測と実結果。次の同条件の比較へ渡す。"""
        if not track or not car_model or not isinstance(outcome, dict) or not outcome.get("calc_id"):
            return None
        if type(cust_id) is not int or cust_id <= 0 or type(outcome.get("cust_id")) is not int or outcome["cust_id"] != cust_id:
            return None
        record = self._record(track, car_model, caution_state or "unknown")
        pits = record.get("pit_samples", [])
        stored = dict(outcome, timestamp=datetime.now(timezone.utc).isoformat(),
                      sample_id=pits[-1].get("sample_id") if pits else None)
        kept = [o for o in record.get("compare_outcomes", [])
                if (o.get("cust_id"), o.get("calc_id")) != (cust_id, stored["calc_id"])]
        record["compare_outcomes"] = (kept + [stored])[-MAX_SAMPLES:]
        self._save()
        return summarize_record(record, cust_id)

    def observe_normal_tick(self, *, track, car_model, caution_state, session_time,
                            lap_dist_pct, previous_lap_dist_pct, on_pit_road,
                            on_track, player_track_surface, session_num):
        if not track or not car_model:
            self._normal_start = None
            return None
        caution = caution_state or "unknown"
        record = self._record(track, car_model, caution)
        entry, exit_pct, now = (record.get("pit_entry_pct"),
                                record.get("pit_exit_pct"), _num(session_time))
        if entry is None or exit_pct is None or now is None:
            return None
        # Calibration is fail-closed: IsOnTrack alone may not distinguish every
        # four-wheels-off excursion, so require the SDK surface enum's OnTrack
        # value (3) as independent confirmation.
        if on_pit_road or not on_track or player_track_surface != 3:
            self._normal_start = None
            return None
        key = condition_key(track, car_model, caution)
        if crossed_forward(previous_lap_dist_pct, lap_dist_pct, entry):
            self._normal_start = {"time": now, "session_num": session_num, "key": key}
        start = self._normal_start
        if (start and start["key"] == key and start["session_num"] == session_num
                and crossed_forward(previous_lap_dist_pct, lap_dist_pct, exit_pct)):
            elapsed = now - start["time"]
            self._normal_start = None
            if not 1.0 < elapsed < 180.0:
                return None
            record["normal_samples"] = (record["normal_samples"] + [{
                "normal_segment_s": round(elapsed, 3),
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "session_num": session_num,
                "calculator_version": CALCULATOR_VERSION,
            }])[-MAX_SAMPLES:]
            _reconcile_observed_losses(record)
            self._save()
            return summarize_record(record)
        return None
