/**
 * Stage 0 regression tests: no simulated publishing, no fake IDs, no secret fallbacks.
 * Run with: npm test
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

// Secrets must be present for config to load. These are test-only values.
process.env.JWT_SECRET = process.env.JWT_SECRET || 'test-only-jwt-secret-0123456789abcdef-xyz';
process.env.ENCRYPTION_KEY = process.env.ENCRYPTION_KEY || 'test-only-encryption-key-0123456789abcdef';

// Load adapters without any provider credentials configured.
delete process.env.INSTAGRAM_APP_ID;
delete process.env.INSTAGRAM_APP_SECRET;
delete process.env.LINKEDIN_CLIENT_ID;
delete process.env.LINKEDIN_CLIENT_SECRET;

// eslint-disable-next-line @typescript-eslint/no-var-requires
const { platformAdapters } = require('../services/platformAdapters');

const opts = { mediaUrl: 'https://example.com/a.jpg', mediaType: 'image' as const };

test('every adapter refuses to publish when no real provider call is possible', async () => {
  const seen = new Set<unknown>();
  for (const [name, adapter] of Object.entries<any>(platformAdapters)) {
    const result = await adapter.publish('token', 'account-id', 'Hello world', opts);
    assert.equal(result.success, false, `${name} must not report success`);
    assert.equal(result.platformPostId, undefined, `${name} must not return a platform post ID`);
    assert.ok(result.error && result.error.length > 0, `${name} must return an explicit error`);
    seen.add(adapter);
  }
  assert.ok(seen.size > 0);
});

test('encryption refuses to run without an ENCRYPTION_KEY', () => {
  const { encryptToken } = require('../utils/encryption');
  const saved = process.env.ENCRYPTION_KEY;
  delete process.env.ENCRYPTION_KEY;
  try {
    assert.throws(() => encryptToken('secret'), /ENCRYPTION_KEY/);
  } finally {
    process.env.ENCRYPTION_KEY = saved;
  }
});

test('encryption round-trips with a configured key', () => {
  const { encryptToken, decryptToken } = require('../utils/encryption');
  const enc = encryptToken('abc-token');
  assert.notEqual(enc, 'abc-token');
  assert.equal(decryptToken(enc), 'abc-token');
});

test('config has no hard-coded fallback secrets', () => {
  const saved = process.env.JWT_SECRET;
  delete require.cache[require.resolve('../config')];
  delete process.env.JWT_SECRET;
  try {
    assert.throws(() => require('../config'), /JWT_SECRET/);
  } finally {
    process.env.JWT_SECRET = saved;
    delete require.cache[require.resolve('../config')];
  }
});
