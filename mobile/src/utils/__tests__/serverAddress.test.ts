import assert from 'node:assert/strict';
import test from 'node:test';
import { normalizeServerAddress, ServerAddressError } from '../serverAddress.js';

test('accepts a hotel host with or without https and returns the bare origin', () => {
  assert.equal(normalizeServerAddress('pms.otelim.com'), 'https://pms.otelim.com');
  assert.equal(normalizeServerAddress(' https://PMS.Otelim.local/ '), 'https://pms.otelim.local');
  assert.equal(normalizeServerAddress('https://192.168.1.20:8443'), 'https://192.168.1.20:8443');
});

test('refuses clear text, credentials, paths and empty input', () => {
  for (const bad of ['', 'http://pms.otelim.com', 'https://user:pass@pms.otelim.com', 'https://pms.otelim.com/api', 'https://pms.otelim.com/?x=1', 'ftp://pms.otelim.com', 'https://']) {
    assert.throws(() => normalizeServerAddress(bad), ServerAddressError, bad);
  }
});
