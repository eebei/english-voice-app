'use strict';
const assert = require('node:assert/strict');
const H = require('./tests-fullrenderer-harness');

async function run() {
  let completeTts;
  let audioPlays = 0;
  const h = H.boot({
    audioPlay: () => { audioPlays++; return Promise.resolve(); },
    tts: (_url, _init, _state, response) =>
      new Promise(resolve => { completeTts = () => resolve(response(200, {}, JSON.stringify({ audioContent: 'AAAA' }))); })
  });
  try {
    await h.sleep(150);
    h.enterRace({ race: 'sub:test', track: 'Monza', car: 'GT3' });
    const seed = (gap, number = '3') => h.ev(`
      lastTelemetryAt=Date.now(); iracingLive=true; voiceOn=true; selMode='race';
      lastTelemetry={race_instance_id:'sub:test',bridge_process_epoch:'e1',session_num:2,
        lap:8,lap_dist_pct:0.4,session_type:'Race',lifecycle_state:'RACING',source_frame_sequence:1,finish_crossings_status:'valid',finish_crossings_authority:10,
        pace_anchor:{sequence:1,sampled_at:Date.now()/1000,session_time_s:400,own_completed_lap:7,cars:{2:{carNumber:${JSON.stringify(number)},rows:[6.8,6.2,5.6].map((gapS,i)=>({scope:['sub:test','e1',2,0],atSessionS:180+107*i,pointId:'player_midlap',gapSource:'physical_traffic_gap',carIdx:2,carNumber:${JSON.stringify(number)},direction:'behind',lap:5+i,comparable:true,ownLapS:107,rivalLapS:106.4,gapS}))}}},on_track:true,on_pit_road:false,class_pos:5,
        competitors:[{car_idx:2,car_number:${JSON.stringify(number)},class_pos:6,on_pit:false,track_surface:3,progress_delta:0.04,pace_completed_lap:7,rel_gap_s:${gap}}],
        gap_authority:{behind:{direction:'behind',target_car_idx:2,gap_s:${gap},sampled_at:Date.now()/1000}}};
    `);
    const question = '後ろのゼッケン3番が3秒圏まであと何周？';
    seed(4);
    const chatCount = h.state.chats.length;
    h.ev('speakGateActive=true; speakWindowOk=false;');
    await h.say(question);
    assert.equal(h.state.chats.length, chatCount);
    assert.equal(h.ev("speakQueue.find(q=>q.kind==='rear_rival_forecast').prio"), 3);
    seed(2.8);
    h.ev('speakWindowOk=true; drainQueue();');
    await h.sleep(50);
    assert.match(h.ev('currentSpeakItem.text'), /#3。3秒圏にはもう入ってる/);
    seed(2.8, '88');
    const audioBefore = audioPlays;
    completeTts();
    await h.sleep(100);
    assert.ok(h.diag(/stale_precondition.*rear_rival_forecast/).length > 0);
    assert.equal(audioPlays, audioBefore);
    assert.equal(h.state.chats.length, chatCount);
    seed(5.4);
    h.ev('lastTelemetry.lap=8; lastTelemetry.last=107; lastTelemetry.lap_valid_clean=true; Object.assign(lastTelemetry.competitors[0], {lap:8,last_lap_s:106.7}); observeRelativePace(lastTelemetry);');
    seed(5.4);
    h.ev('lastTelemetry.lap=9; lastTelemetry.last=107; lastTelemetry.lap_valid_clean=true; Object.assign(lastTelemetry.competitors[0], {lap:9,last_lap_s:106.7}); observeRelativePace(lastTelemetry);');
    assert.equal(h.ev("handleRearRivalForecast('後ろの3番が13秒以内になるまであと何周？')"), false);
    const secondAudioCount=audioPlays;
    await h.say(question);
    await h.sleep(100);
    assert.match(h.ev('currentSpeakItem.text'), /3秒圏まで約4周/);
    seed(5.35);
    await h.sleep(450);
    completeTts();
    await h.sleep(100);
    assert.ok(audioPlays>secondAudioCount,'500ms jittered PTT forecast should play');
    h.state.audios.forEach(audio => audio.finish());
    seed(5.4);
    await h.say(question);
    await h.sleep(100);
    assert.match(h.ev('currentSpeakItem.text'), /3秒圏まで約4周/);
    seed(4.6);
    const beforeLargeChange = audioPlays;
    await h.sleep(450);
    completeTts();
    await h.sleep(100);
    assert.equal(audioPlays, beforeLargeChange, 'more than one lap of drift must discard the PTT audio');
    for (const [ending, expected] of [
      ['あとどのくらい？', /約4周/], ['何秒後？', /およそ.*秒/], ['いつ入る？', /約4周/]
    ]) {
      seed(5.4);
      await h.say('後ろのゼッケン3番が3秒圏まで'+ending);
      await h.sleep(100);
      assert.match(h.ev('currentSpeakItem.text'), expected);
      const prior = audioPlays;
      seed(5.45);
      await h.sleep(450);
      completeTts();
      await h.sleep(100);
      assert.equal(audioPlays,prior+1,'same-car minor jitter still speaks: '+ending);
      h.state.audios.forEach(audio=>audio.finish());
    }
    console.log('✅ rear forecast actual renderer takes PTT, composes fresh, and drops target change during TTS');
  } finally {
    h.dom.window.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
