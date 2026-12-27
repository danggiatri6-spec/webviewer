import assert from 'node:assert/strict';
import { SlReconnectBackoff } from '../web/src/world/sl_backoff.js';

const b = new SlReconnectBackoff({ baseMs: 1000, maxMs: 15000 });
assert.equal(b.shouldPollNow(1000), true);
assert.equal(b.statusSummary(), '');

// Permanent errors do not back off; caller should drop session
assert.equal(SlReconnectBackoff.isPermanentError('unknown_session'), true);
assert.equal(SlReconnectBackoff.isPermanentError('network_error'), false);
const perm = b.recordFailure('unknown_session', 1000);
assert.equal(perm.permanent, true);
assert.equal(b.failures, 0);

// Exponential backoff: 1s -> 2s -> 4s -> 8s -> 15s (capped)
const f1 = b.recordFailure('network_error', 10000);
assert.equal(f1.permanent, false);
assert.equal(f1.delayMs, 1000);
assert.equal(b.shouldPollNow(10500), false);
assert.equal(b.shouldPollNow(11000), true);
assert.ok(b.statusSummary().includes('第 1 次'));

assert.equal(b.recordFailure('http_502', 11000).delayMs, 2000);
assert.equal(b.recordFailure('http_503', 13000).delayMs, 4000);
assert.equal(b.recordFailure('http_504', 17000).delayMs, 8000);
assert.equal(b.recordFailure('network_error', 25000).delayMs, 15000);
assert.equal(b.recordFailure('network_error', 40000).delayMs, 15000);

// Success resets state and reports recovery
assert.equal(b.recordSuccess(), true);
assert.equal(b.failures, 0);
assert.equal(b.shouldPollNow(0), true);
assert.equal(b.recordSuccess(), false);

console.log('[PASS] SlReconnectBackoff: permanent vs transient errors, 1s->15s cap, recovery reset\nRESULT: PASS');
