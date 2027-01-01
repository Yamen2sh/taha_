/* node --test halaqat/tests_js/offline.test.js */
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../static/halaqat/js/offline.js'), 'utf8');

function setup(responses) {
  const store = {};
  const badge = {querySelector: () => ({})};
  const context = {
    window: {addEventListener: () => {}},
    document: {addEventListener: () => {}, dispatchEvent: () => {}, getElementById: () => badge},
    navigator: {onLine: true},
    localStorage: {getItem: k => store[k] || null, setItem: (k, v) => { store[k] = v; }},
    fetch: async url => responses[url],
    URLSearchParams, CustomEvent: function () {},
  };
  vm.runInNewContext(source, context);
  const sync = context.window.TahaSync;
  const queued = () => JSON.parse(store.taha_sync_queue_v1 || '[]').map(x => x.url);
  const failed = () => JSON.parse(store.taha_sync_failed_v1 || '[]').map(x => x.url);
  return {sync, queued, failed};
}
const res = (status, json, redirected = false) => ({
  status, ok: status < 300, redirected,
  json: async () => { if (!json) throw new Error('html'); return json; },
});

test('expired session keeps the queue', async () => {
  const s = setup({'/a': res(200, null, true)});
  s.sync.enqueue('/a', 'x=1');
  await s.sync.flush();
  assert.deepEqual(s.queued(), ['/a']);
});

test('server error does not block; rejection is kept visible', async () => {
  const s = setup({'/a': res(500), '/b': res(200, {ok: true}), '/c': res(400, {ok: false, error: 'no'})});
  for (const u of ['/a', '/b', '/c']) s.sync.enqueue(u, 'x=1');
  await s.sync.flush();
  assert.deepEqual(s.queued(), ['/a']);
  assert.deepEqual(s.failed(), ['/c']);
});
