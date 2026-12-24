'use strict';
const assert = require('node:assert/strict');
const H = require('./tests-fullrenderer-harness');

async function run() {
  let authority = 'llm';
  const h = H.boot({chat:()=>({text:'状況に合わせて落ち着いて走ろう。',authority}),user:{id:77}});
  try {
    await h.sleep(200);
    h.enterRace();
    h.set('currentSessionCustId',7);
    h.w.localStorage.setItem('pw_auth_user',JSON.stringify({id:77}));
    h.w.localStorage.setItem('pw_auth_token','offline-test-token');
    const identity=h.ev('currentMemoryIdentity()');
    const race={userId:identity.userId,custId:identity.custId,owner_ref:identity.ownerRef,
      track:identity.track,car:identity.car,race_instance_id:'sub:1001',subsessionId:1001,
      recordedAt:new Date().toISOString(),raceRecordId:'synthetic-race',startPos:10,finishPos:8,incidents:1};
    h.w.localStorage.setItem('pw_raceHistory',JSON.stringify([race]));
    const key='pw_memory_brain_evaluations_v1';
    const old=Array.from({length:20},(_,i)=>({...race,memory_id:'eval|'+i}));
    h.w.localStorage.setItem(key,JSON.stringify(old));
    for(let n=0;n<14;n++){
      assert.equal(h.ev("prepareMemoryBrain('走りについて相談したい').result.available"),true);
      h.ev("addMsg('ai','現在データによる定型の返答。');");
    }
    assert.deepEqual(h.json(key),old);
    assert.equal(h.state.chats.length,0);
    authority='deterministic';
    await h.say('走りについて相談したい');
    assert.match(h.state.chats.at(-1).profileNote,/LUNA MEMORY BRAIN/);
    assert.equal(h.json(key).length,20);
    authority='llm';
    await h.say('走りについて相談したい');
    assert.equal(h.json(key).length,21);
    assert.equal(h.json(key).at(-1).delivery,'displayed');
    assert.equal(h.json(key).at(-1).memory_supplied,true);
    assert.deepEqual(h.json(key).slice(0,20),old);
    h.set('voiceOn',false);
    await h.say('走りについて相談したい','ptt');
    assert.equal(h.json(key).length,21,'voice-off PTT is not audible delivery');
    h.set('voiceOn',true);
    await h.say('走りについて相談したい','ptt');
    for(let i=0;i<20;i++){
      h.state.audios.forEach(audio=>audio.finish());
      await h.sleep(20);
    }
    assert.equal(h.json(key).length,22,'fully delivered PTT saves once');
    assert.equal(h.json(key).at(-1).delivery,'audible_completed');
    console.log('PASS 14 local replies, retained evaluations, deterministic reply, typed delivery, voice-off and delivered PTT');
  } finally {
    h.dom.window.close();
  }
}
run().catch(error=>{console.error(error);process.exitCode=1;});
