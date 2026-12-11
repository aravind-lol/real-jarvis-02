const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function orb() {
  const html = readFileSync(path.join(__dirname, '..', 'orb.html'), 'utf8');
  const source = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)[1];
  const sent = [], relayed = [], timers = new Map();
  let timer = 0;
  const shell = {
    window: {},
    setTimeout(fn) { const id = ++timer; timers.set(id, fn); return id; },
    clearTimeout(id) { timers.delete(id); },
    sent, relayed
  };
  vm.runInNewContext(source.replace(/\}\)\(\);\s*$/, `
    on=true; ready=true; startedAt=Date.now();
    ws={readyState:1,send(data){sent.push(JSON.parse(data))}};
    relay=function(event){relayed.push(event)};
    window.test={onMessage,apply,delegate,runToolCall,releaseHeld,flush,send2,
      state(){return {working,speaking}},
      playPending(){playing.add({stop(){relayed.push({type:'audio-stopped'})}});speaking=true;turnDone=false},
    };
  })();`), shell);
  return {api:shell.window.test, sent, relayed, timers};
}

const append = (delegationId, content, kind = 'commentary') =>
  ({commands:[{type:'append',delegationId,kind,content}]});
const text = message => message.clientContent?.turns[0].parts[0].text;

test('actual orb handler stops buffered audio on Gemini interruption', () => {
  const {api, relayed} = orb();
  api.playPending();
  api.onMessage({serverContent:{interrupted:true}});
  assert.equal(api.state().speaking, false);
  assert.ok(relayed.some(x => x.type === 'audio-stopped'));
});

test('native cancellation silences both held and late results', () => {
  const {api, sent, relayed} = orb();
  api.onMessage({serverContent:{inputTranscription:{text:'Actually, yesterday'}}});
  api.apply(append('old','held old result'));
  api.onMessage({toolCallCancellation:{ids:['old']}});
  api.apply(append('old','late old result'));
  api.releaseHeld();
  api.apply(append('new','Yesterday passed.'));
  assert.ok(relayed.some(x => x.type === 'cancel' && x.id === 'old'));
  assert.deepEqual(sent.map(text), ['[Jarvis] Yesterday passed.']);
  assert.equal('delegationId' in sent[0], false);
});

test('relay supersession removes outbound result already queued behind speech', () => {
  const {api, sent} = orb();
  api.playPending();
  api.apply(append('old','queued first'));
  api.apply({commands:[{type:'superseded',delegationId:'old'}]});
  api.onMessage({serverContent:{interrupted:true}});
  api.apply(append('new','current'));
  assert.deepEqual(sent.map(text), ['[Jarvis] current']);
});

test('unrelated interruption does not mute a valid pending result', () => {
  const {api, sent} = orb();
  api.playPending();
  api.onMessage({serverContent:{interrupted:true}});
  api.apply(append('other','still relevant'));
  assert.deepEqual(sent.map(text), ['[Jarvis] still relevant']);
});

test('one working receipt uses the original Gemini ID and speaking can continue', async () => {
  const {api, sent, relayed} = orb();
  api.runToolCall({name:'delegate',id:'original/id'});
  api.apply(append('original/id','checking','thinking'));
  await new Promise(setImmediate);
  assert.equal(relayed.find(x => x.type === 'delegate').id, 'original/id');
  assert.equal(sent[0].toolResponse.functionResponses[0].id, 'original/id');
  assert.equal(api.state().working, true);
  api.apply(append('original/id','done now'));
  assert.equal(api.state().working, false);
});
