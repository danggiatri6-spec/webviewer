// Exponential backoff & transient disconnect recovery for SL gateway polling.
//
// Distinguishes permanent session loss (`unknown_session`) from transient mobile
// network switches (Wi-Fi <-> 5G, gateway 502/503/504, fetch Abort/TypeError),
// backing off smoothly from 1s up to 15s and resetting immediately on recovery.

export const PERMANENT_SL_ERRORS = new Set(['unknown_session', 'unauthorized', 'forbidden']);

export class SlReconnectBackoff {
  constructor({ baseMs = 1000, maxMs = 15000 } = {}) {
    this.baseMs = Math.max(250, Number(baseMs) || 1000);
    this.maxMs = Math.max(this.baseMs, Number(maxMs) || 15000);
    this.failures = 0;
    this.nextAllowedAt = 0;
    this.lastError = '';
  }

  static isPermanentError(errorCode) {
    return PERMANENT_SL_ERRORS.has(String(errorCode || '').trim().toLowerCase());
  }

  recordSuccess() {
    const recovered = this.failures > 0;
    this.failures = 0;
    this.nextAllowedAt = 0;
    this.lastError = '';
    return recovered;
  }

  recordFailure(errorCode = 'network_error', nowMs = Date.now()) {
    const code = String(errorCode || 'network_error');
    if (SlReconnectBackoff.isPermanentError(code)) {
      this.lastError = code;
      return { permanent: true, delayMs: 0, failures: this.failures };
    }
    this.failures += 1;
    const delayMs = Math.min(this.maxMs, this.baseMs * Math.pow(2, this.failures - 1));
    this.nextAllowedAt = Number(nowMs) + delayMs;
    this.lastError = code;
    return { permanent: false, delayMs, failures: this.failures };
  }

  shouldPollNow(nowMs = Date.now()) {
    if (this.failures === 0) return true;
    return Number(nowMs) >= this.nextAllowedAt;
  }

  statusSummary() {
    if (this.failures === 0) return '';
    return `网络波动，正在自动重连 SL 网关（第 ${this.failures} 次重试）…`;
  }
}
