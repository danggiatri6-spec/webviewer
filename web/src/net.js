// WebSocket client for the webviewer-player/1 protocol (see docs/player-protocol-v1.md).
// The browser is an unprivileged view layer: it sends hello / input / ping and
// player actions (chat / touch / sit / stand / pay); every outcome is decided
// by the host and broadcast back (state, chat, *_result, wallet).

export const PROTOCOL = 'webviewer-player/1';

export class NetClient {
  constructor(url, handlers = {}) {
    this.url = url;
    this.handlers = handlers;
    this.ws = null;
    this.handshaken = false;
    this.closedByUser = false;
    this.retryMs = 400;
    this.retryTimer = null;
    this.rttMs = null;
    this._pingTimer = null;
  }

  connect() {
    this.closedByUser = false;
    this._open();
  }

  close() {
    this.closedByUser = true;
    clearTimeout(this.retryTimer);
    clearInterval(this._pingTimer);
    if (this.ws) {
      try { this.ws.close(); } catch (_) { /* ignore */ }
    }
  }

  _open() {
    clearTimeout(this.retryTimer);
    let ws;
    try {
      ws = new WebSocket(this.url);
    } catch (err) {
      this._scheduleReconnect();
      return;
    }
    this.ws = ws;
    this.handshaken = false;

    ws.onopen = () => {
      this.retryMs = 400;
      this.send({ type: 'hello', protocol: PROTOCOL });
      this._pingTimer = setInterval(() => {
        this.send({ type: 'ping', t: Date.now() });
      }, 2000);
    };
    ws.onmessage = (ev) => {
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch (_) {
        return;
      }
      if (!msg || typeof msg.type !== 'string') return;
      switch (msg.type) {
        case 'hello_ok':
          this.handshaken = true;
          this.handlers.onHelloOk?.(msg);
          break;
        case 'state':
          this.handlers.onState?.(msg);
          break;
        case 'error':
          this.handlers.onError?.(msg.code || 'error', msg.message || '');
          break;
        case 'chat':
          this.handlers.onChat?.(msg);
          break;
        case 'chat_log':
          this.handlers.onChatLog?.(msg.messages || []);
          break;
        case 'touch_result':
          this.handlers.onTouchResult?.(msg);
          break;
        case 'sit_result':
          this.handlers.onSitResult?.(msg);
          break;
        case 'stand_result':
          this.handlers.onStandResult?.(msg);
          break;
        case 'pay_result':
          this.handlers.onPayResult?.(msg);
          break;
        case 'wallet':
          this.handlers.onWallet?.(msg);
          break;
        case 'session':
          this.handlers.onSession?.(msg);
          break;
        case 'pong':
          if (typeof msg.t === 'number') {
            this.rttMs = Math.max(0, Date.now() - msg.t);
          }
          break;
        default:
          break;
      }
    };
    ws.onclose = () => {
      this.handshaken = false;
      clearInterval(this._pingTimer);
      this.handlers.onClose?.();
      if (!this.closedByUser) this._scheduleReconnect();
    };
    ws.onerror = () => {
      try { ws.close(); } catch (_) { /* ignore */ }
    };
  }

  _scheduleReconnect() {
    clearTimeout(this.retryTimer);
    this.handlers.onDisconnected?.();
    this.retryTimer = setTimeout(() => this._open(), this.retryMs);
    this.retryMs = Math.min(4000, Math.round(this.retryMs * 1.6));
  }

  send(obj) {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return false;
    this.ws.send(JSON.stringify(obj));
    return true;
  }
}