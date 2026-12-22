'use strict';
const assert = require('node:assert/strict');
const { paceForecast, pushAdvice, tyreAdvice } = require('./desktop/pace-evidence');

const nowMs=500000;
const current={ scope:'monza-2-e1', carNumber:'15', carIdx:8, sameClass:true, sameLap:true,
  ownOnTrack:true, rivalOnTrack:true, ownOnPit:false, rivalOnPit:false, positionOffset:1,
  gapS:10.15, gapSource:'sdk_est_time', at:nowMs };
function paired(direction, gaps) {
  return gaps.map((gapS, i)=>({ scope:current.scope, carNumber:'15', carIdx:8, direction,
    pointId:'fixture-same-point', gapSource:'sdk_est_time', lap:8+i, at:nowMs-(2-i)*110000,
    comparable:true, ownLapS:122.118, rivalLapS:direction==='behind'?117.348:126.888, gapS }));
}
// Gap sequence condensed from the #15 log. Lap differences and common-point tags
// are deliberately supplied adversarial fixture values, not observed paired laps.
const wrong=paceForecast({direction:'behind',rows:paired('behind',[6.74,8.1,10.15]),current,remainingLaps:5,nowMs});
assert.equal(wrong.reason,'pace_and_gap_do_not_confirm_closing');
assert.equal(paceForecast({direction:'behind',rows:[],current,remainingLaps:5,nowMs}).reason,'three_comparable_paired_laps_required');
const rear={ ...current,gapS:5,positionOffset:3 };
const rows=paired('behind',[7.4,6.3,5.1]);
const estimate=paceForecast({direction:'behind',rows,current:rear,remainingLaps:4,nowMs});
assert.equal(estimate.state,'estimate');
assert.ok(Math.abs(estimate.evidence.closingPerLap-1.15)<1e-9);
assert.equal(estimate.evidence.carNumber,'15');
for (const [patch, reason] of [
  [{sameLap:false},'target_identity_or_position_unconfirmed'],
  [{positionOffset:4},'target_identity_or_position_unconfirmed'],
  [{rivalOnPit:true},'target_identity_or_position_unconfirmed'],
  [{at:nowMs-5001},'stale_or_missing_gap'],
  [{carNumber:'99'},'three_comparable_paired_laps_required'],
  [{gapSource:'f2'},'three_comparable_paired_laps_required']
]) {
  assert.equal(paceForecast({direction:'behind',rows,current:{ ...rear,...patch },remainingLaps:4,nowMs}).reason,reason);
}
assert.equal(paceForecast({direction:'behind',rows,current:rear,remainingLaps:1,nowMs}).state,'beyond_finish');
const ahead=paceForecast({direction:'ahead',rows:paired('ahead',[5.4,4.3,3.1]),
  current:{...current,gapS:3,positionOffset:-1},remainingLaps:5,nowMs});
assert.equal(ahead.state,'estimate');
assert.equal(ahead.reach,0.5);
assert.equal(pushAdvice({forecast:ahead,rearClear:true,tyresReady:true}),true);
assert.equal(pushAdvice({forecast:ahead,rearClear:false,tyresReady:true}),false);
assert.equal(pushAdvice({forecast:ahead,rearClear:true,tyresReady:null}),false);

const lap=(n, lapS)=>({lap:n,lapS,valid:true,conditionKey:'monza-gt3-dry-similar-load',stintKey:'stint-1'});
const baseline=[lap(1,107),lap(2,107),lap(3,107)];
const recent=[lap(4,107.6),lap(5,107.6),lap(6,107.6)];
const decline=tyreAdvice({baseline,recent,relevant:true,measurement:{available:true,source:'pit_return',celsius:91}});
assert.equal(decline.available,true);
assert.equal(decline.temperature,null);
assert.equal(decline.cause,'unconfirmed');
assert.equal(decline.checkAfterLaps,2);
assert.equal(tyreAdvice({baseline,recent,relevant:false}).available,false);
assert.equal(tyreAdvice({baseline,recent:recent.map(row=>({...row,lapS:107.5})),relevant:true}).available,false);
assert.equal(tyreAdvice({baseline,recent:[recent[0],{...recent[1],valid:false},recent[2]],relevant:true}).available,false);
for (const period of [138,160,230]) {
  const makeRows = elapsed => paired('behind',[7.4,6.3,5.1]).map((row,i)=>({
    ...row, ownLapS:period, rivalLapS:period-1.2, at:nowMs-(elapsed+(2-i)*period)*1000
  }));
  const predict = (rows,current=rear) => paceForecast({direction:'behind',rows,current,remainingLaps:4,nowMs});
  assert.equal(predict(makeRows(period-5)).state,'estimate');
  assert.equal(predict(makeRows(period+5)).reason,'stale_anchor_lap');
  const missing=makeRows(30); missing[1].lap=missing[0].lap;
  assert.equal(predict(missing).reason,'three_comparable_paired_laps_required');
  const jitter=predict(makeRows(30),{...rear,gapS:5.11});
  assert.equal(jitter.state,'estimate');
  assert.equal(predict(makeRows(30),{...rear,gapS:5.30,widening:true}).reason,'pace_and_gap_do_not_confirm_closing');
  const wrongInterval=makeRows(30); wrongInterval[1].at-=period*500;
  assert.equal(predict(wrongInterval).reason,'three_comparable_paired_laps_required');
}
assert.equal(tyreAdvice({baseline,recent:[lap(4,107),lap(5,107),lap(6,108.9)],relevant:true}).available,false);
console.log('✅ paired pace and tyre advice: rear expansion, matching closings, authority limits, ahead push and measured pace decline');
