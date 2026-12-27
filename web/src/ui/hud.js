// DOM overlay controller for the webviewer Player HUD.

export class Hud {
  constructor() {
    this.$ = (id) => document.getElementById(id);
    this.hud = this.$('hud');
    this.badgeNet = this.$('badgeNet');
    this.sceneTitle = this.$('sceneTitle');
    this.sceneSub = this.$('sceneSub');
    this.pos = this.$('hudPos');
    this.state = this.$('hudState');
    this.fps = this.$('hudFps');
    this.prompt = this.$('prompt');
    this.touchUi = this.$('touchUi');
    this.reconnect = this.$('reconnect');
    this.toastEl = this.$('toast');
    this.loading = this.$('loading');
    this.loadingText = this.$('loadingText');
    this.fatalEl = this.$('fatal');
    this.fatalText = this.$('fatalText');
    this._toastTimer = null;
    this._lastToast = '';
  }

  setLoadingText(text) {
    this.loadingText.textContent = text;
  }

  hideLoading() {
    this.loading.classList.add('hidden');
  }

  showHud(show) {
    this.hud.classList.toggle('hidden', !show);
  }

  fatal(text) {
    this.loading.classList.add('hidden');
    this.fatalText.textContent = text;
    this.fatalEl.classList.remove('hidden');
  }

  setSession(session, sceneDesc) {
    this.sceneTitle.textContent = sceneDesc.scene.title || session.scene.id;
    const ver = sceneDesc.scene.formatVersion;
    const terrain = sceneDesc.world.hasTerrain ? `${sceneDesc.world.terrain.grid[0]}×${sceneDesc.world.terrain.grid[1]} 高度场` : '无地形';
    const water = sceneDesc.world.hasWater ? '水面' : '无水面';
    const models = (sceneDesc.models || []).length;
    this.sceneSub.textContent = `${sceneDesc.scene.id} · pack v${ver} · ${terrain} · ${water} · ${models} 个模型`;
  }

  setNet(kind) {
    this.badgeNet.classList.remove('ok', 'bad');
    if (kind === 'ok') {
      this.badgeNet.textContent = '已连接 · C++ Host';
      this.badgeNet.classList.add('ok');
    } else if (kind === 'reconnecting') {
      this.badgeNet.textContent = '重连中…';
      this.badgeNet.classList.add('bad');
    } else {
      this.badgeNet.textContent = '连接中…';
    }
  }

  setReconnect(show) {
    this.reconnect.classList.toggle('hidden', !show);
  }

  setPromptVisible(show) {
    this.prompt.classList.toggle('hidden', !show);
  }

  setTouchVisible(show) {
    this.touchUi.classList.toggle('hidden', !show);
  }

  setFps(fps) {
    this.fps.textContent = `${fps} fps`;
  }

  setState(state) {
    const [x, y, z] = state.pos;
    this.pos.textContent = `x ${x.toFixed(1)}  y ${y.toFixed(1)}  z ${z.toFixed(1)}`;
    if (state.flying) {
      this.state.textContent = `飞行中 · 地表 z ${state.groundZ.toFixed(1)}`;
    } else if (state.onGround) {
      this.state.textContent = `地面行走 · 地表 z ${state.groundZ.toFixed(1)}`;
    } else {
      this.state.textContent = `空中 · 地表 z ${state.groundZ.toFixed(1)}`;
    }
  }

  toast(message, ms = 4200) {
    if (!message) return;
    if (message === this._lastToast && !this.toastEl.classList.contains('hidden')) return;
    this._lastToast = message;
    this.toastEl.textContent = message;
    this.toastEl.classList.remove('hidden');
    clearTimeout(this._toastTimer);
    this._toastTimer = setTimeout(() => {
      this.toastEl.classList.add('hidden');
      this._lastToast = '';
    }, ms);
  }
}