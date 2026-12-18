"""320 P-3 試験の入力：実 PitLossCalibrator の要約を作る（保存→読み直し→get_summary）。JSONを標準出力へ。"""
import json, os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'irsdk-bridge'))
import pit_loss_calibrator as m

TRACK, CAR = 'T Full', 'GT3'


def fuel(i, litres, stall, tire='none', classification='calibration'):
    return {'sample_id': 's%d' % i, 'classification': classification, 'tire_service': tire,
            'fuel_added_l': litres, 'stall_s': stall, 'lane_total_s': stall + 14.0,
            'service_profile_version': m.SERVICE_PROFILE_VERSION}


def summary(pits, normals=3, caution_normals=0):
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, 'cal.json')
        store = m.PitLossCalibrator(path)
        record = store._record(TRACK, CAR, 'green')
        record['pit_samples'] = pits
        record['normal_samples'] = [{'normal_segment_s': 6.0}] * normals
        if caution_normals:
            yellow = store._record(TRACK, CAR, 'caution')
            yellow['normal_samples'] = [{'normal_segment_s': 9.0}] * caution_normals
        store._save()
        reloaded = m.PitLossCalibrator(path)          # 再起動後も同じ実測を使う
        return {'same': reloaded.get_summary(TRACK, CAR, 'green'), 'other_track': reloaded.get_summary('Spa', CAR, 'green'),
                'caution': reloaded.get_summary(TRACK, CAR, 'caution')}


print(json.dumps({
    'none': summary([]),
    'one': summary([fuel(1, 34.81, 23.48)]),
    'same_amount': summary([fuel(1, 30.0, 20.0), fuel(2, 30.0, 20.4)]),
    'tyre_mixed': summary([fuel(1, 34.81, 23.48), fuel(2, 20.0, 30.0, tire='changed')]),
    'tyre_only': summary([fuel(1, 34.81, 30.0, tire='changed'), fuel(2, 20.0, 30.0, tire='unknown')]),
    'yellow_normals': summary([fuel(1, 34.81, 23.48)], caution_normals=2),
    'full': summary([fuel(1, 20.0, 15.0), fuel(2, 40.0, 25.0)]),
}, ensure_ascii=False, default=str))
