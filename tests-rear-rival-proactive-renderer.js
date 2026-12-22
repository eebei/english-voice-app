'use strict';
const assert = require('node:assert/strict');
const H = require('./tests-fullrenderer-harness');

async function run() {
  const h = H.boot({
    tts: (_url, _init, _state, response) =>
      new Promise(resolve => setTimeout(() => resolve(response(200, {}, JSON.stringify({audioContent:'AAAA'}))), 500))
  });
  try {
    await h.sleep(200);
    h.enterRace({ race: 'sub:321', track: 'Monza', car: 'GT3' });
    const frame = (gap, overrides = {}) => ({
      race_instance_id:'sub:321', bridge_process_epoch:'e1', session_num:2,
      lap:11, lap_dist_pct:0.4, session_type:'Race', lifecycle_state:'RACING',
      on_track:true, on_pit_road:false, class_pos:5, last:107, lap_valid_clean:true,
      competitors:[{car_idx:2, car_number:'3', class_pos:6, on_pit:false,
        track_surface:3, progress_delta:0.04, lap:11, pace_completed_lap:10, rel_gap_s:gap, last_lap_s:106.7}],
      gap_authority:{behind:{direction:'behind',target_car_idx:2,gap_s:gap,sampled_at:Date.now()/1000}}, ...overrides
    });
    const setLive = (data, gaps=[6.8,6.2,5.6]) => {
      const scope=[data.race_instance_id,data.bridge_process_epoch,data.session_num,0];
      data.source_frame_sequence=1;
      data.finish_crossings_status='valid';
      data.finish_crossings_authority=10;
      data.pace_anchor={sequence:1, sampled_at:Date.now()/1000, session_time_s:700, own_completed_lap:10, cars:{
        2:{carNumber:'3',rows:gaps.map((gapS,i)=>({
          scope, atSessionS:480+107*i, pointId:'player_midlap', gapSource:'physical_traffic_gap',
          carIdx:2, carNumber:'3', direction:'behind', lap:8+i, comparable:true,
          ownLapS:107, rivalLapS:106.4, gapS
        }))}
      }};
      h.set('lastTelemetry', data);
      h.ev("lastTelemetryAt=Date.now(); iracingLive=true; voiceOn=true; selMode='race';");
    };
    const fire = () => h.ev('maybeAnnounceRearRivalForecast()');
    const queued = () => h.ev("speakQueue.filter(item=>item.kind==='rear_rival_notice').length");
    const spoken = () => h.diag(/UTTERANCE_FINAL.*rear_rival_notice.*|UTTERANCE_FINAL.*kind=rear_rival_notice/).filter(line=>/outcome=spoken/.test(line));
    const settle = async () => {
      for (let i=0;i<14;i++){ await h.sleep(50); for (const audio of h.state.audios) audio.finish(); }
    };
    const first = frame(4.2, {lap:10});
    first.competitors[0].lap=10;
    h.set('lastTelemetry', first);
    h.ev('observeRelativePace(lastTelemetry)');
    setLive(frame(13.65),[6.74,10.15,13.65]);
    fire();
    assert.equal(queued(),0,'#15 expanding gap suppresses optimistic pace');
    setLive(frame(5.4),[4.4]);
    fire();
    assert.equal(queued(),0,'one sample cannot trigger notice');
    setLive(frame(5.4));
    h.ev('speakGateActive=true; speakWindowOk=false');
    fire();fire();
    assert.equal(queued(),1,'same threshold deduplicated while blocked');
    h.ev("speak('Safety priority test.',{prio:SPEAK_PRIO.P0_SAFETY,kind:'radio'});");
    await h.sleep(60);
    assert.equal(queued(),1,'P0 bypasses the driving gate while forecast waits');
    await settle(); // finish P0 while the driving gate stays closed
    setLive(frame(6));
    h.ev('speakWindowOk=true; drainQueue();');
    await settle();
    assert.equal(spoken().length,0,'current expansion vetoes queued speech');
    await h.sleep(2100);
    setLive(frame(5.4));
    fire();
    const priorTts = h.state.tts.length-1;
    h.ev('speakWindowOk=true; drainQueue();');
    await h.sleep(100);
    assert.match(h.ev('currentSpeakItem.text'), /3秒圏まで約4周/);
    setLive(frame(5.45));
    await settle();
    assert.ok(spoken().some(line=>/#3.*3秒圏まで約4周/.test(line)),spoken().join('\n'));
    assert.equal(h.state.tts.length, priorTts+1,'500ms TTS with rounding jitter needs only one request');
    fire();
    assert.equal(queued(),0,'spoken threshold is not queued twice');
    setLive(frame(1.2,{lap_dist_pct:0.01}));
    fire();
    assert.equal(queued(),0,'hold numeric forecast until same line crossing');
    setLive(frame(1.2));
    h.ev('speakWindowOk=false;');
    fire();
    assert.equal(queued(),1,'one-second threshold can follow three-second notice');
    const replaced=frame(1.2);
    replaced.competitors[0].car_number='88';
    setLive(replaced);
    h.ev('speakWindowOk=true; drainQueue()');
    await settle();
    assert.equal(spoken().length,1,'queued notice for reused CarIdx must not play');
    const freshSession = frame(4.2, {bridge_process_epoch:'e2',lap:12});
    freshSession.competitors[0].lap=12;
    setLive(freshSession);
    h.ev('observeRelativePace(lastTelemetry);');
    const next = frame(4.2, {bridge_process_epoch:'e2',lap:13});
    next.competitors[0].lap=13;
    setLive(next);
    h.ev('observeRelativePace(lastTelemetry); speakWindowOk=false;');
    fire();
    assert.equal(queued(),1,'new race stream can queue another forecast');
    h.ev('lastTelemetryAt-=6000; speakWindowOk=true; drainQueue()');
    await settle();
    assert.equal(spoken().length,1,'stale same-car forecast never speaks');
    await h.sleep(2100);
    setLive(frame(3.2, {bridge_process_epoch:'e2',lap:13}));
    h.ev('observeRelativePace(lastTelemetry);');
    const countBeforeShort = h.state.tts.length;
    fire();
    await h.sleep(100);
    assert.match(h.ev('currentSpeakItem.text'), /1周以内に3秒圏/);
    setLive(frame(3.24, {bridge_process_epoch:'e2',lap:13}));
    await settle();
    assert.equal(h.state.tts.length,countBeforeShort+1);
    assert.ok(spoken().some(line=>/1周以内に3秒圏/.test(line)));
    console.log('✅ proactive renderer: sample floor, safety, fresh wording, dedupe, line crossing and CarIdx reuse');
  } finally { h.dom.window.close(); }
}
run().catch(error=>{console.error(error);process.exitCode=1;});
