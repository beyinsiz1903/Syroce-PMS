const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

const context = { URL };
context.globalThis = context;
vm.createContext(context);
vm.runInContext(fs.readFileSync(path.join(__dirname, '../pms-origin.js'), 'utf8'), context);
const { normalize, get, DEFAULT_ORIGIN } = context.SyrocePmsOrigin;

test('accepts only an https origin', () => {
  assert.equal(normalize('https://PMS.Otel.local/'), 'https://pms.otel.local');
  assert.equal(normalize('pms.otel.local'), 'https://pms.otel.local');
  assert.equal(normalize('https://pms.otel.local:8443'), 'https://pms.otel.local:8443');
  for (const bad of ['http://pms.otel.local', 'https://user:pw@pms.otel.local', 'https://pms.otel.local/app',
    'https://pms.otel.local/?x=1', 'javascript:alert(1)', '', '   ', null, 42]) {
    assert.equal(normalize(bad), null, String(bad));
  }
});

test('missing or broken setting means the central address', async () => {
  const storage = (value) => ({ get: async (key) => ({ [key]: value }) });
  assert.equal(await get(storage(undefined)), DEFAULT_ORIGIN);
  assert.equal(await get(storage('http://evil.example')), DEFAULT_ORIGIN);
  assert.equal(await get({ get: async () => { throw new Error('x'); } }), DEFAULT_ORIGIN);
  assert.equal(await get(storage('https://pms.otel.local')), 'https://pms.otel.local');
});
