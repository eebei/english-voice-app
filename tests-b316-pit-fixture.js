// 316：戦略比較の通し検査で使う「実測が揃ったピットモデル」（合成値。実測ではない）。
//   値は旧テストが暗黙に使っていた固定10秒・0.4秒/L・レーン12秒に合わせる。
module.exports.fullPitCalibration = (extra = {}) => ({
  pit_model: Object.assign({ stage: 'full', revision: 'fixture00001', fuel_only_sample_count: 3, excluded_reasons: {}, normal_sample_count: 3, normal_segment_s: 20,
    lane_transit_s: { n: 3, median: 12, q1: 10, q3: 14 }, fuel_service: { available: true, fixed_stall_s: 10, fuel_rate_s_per_l: 0.4, sample_count: 3, service_mix: 'fuel_only' },
    last_fuel_only: { sample_id: 'fx-3', fuel_added_l: 30, stall_s: 22 }, samples: [], prediction_error: { stall_s: null, loss_s: null }, compare_outcomes: [] }, extra),
});
