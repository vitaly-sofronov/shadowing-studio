const fs = require('fs');
const path = require('path');
const { JSDOM } = require('jsdom');

const html = fs.readFileSync(path.join(__dirname, '..', 'docs', 'player.html'), 'utf8');

const dom = new JSDOM(html, {
  runScripts: 'dangerously',
  url: 'http://127.0.0.1:8766/player.html',
  pretendToBeVisual: true,
  beforeParse(window) {
    window.fetch = async () => ({ ok: false, status: 404, json: async () => ({}), text: async () => '' });
    window.URL.createObjectURL = () => 'blob:test';
    window.URL.revokeObjectURL = () => {};
    const proto = window.HTMLMediaElement.prototype;
    proto.play = function () { this._paused = false; this.dispatchEvent(new window.Event('play')); return Promise.resolve(); };
    proto.pause = function () { this._paused = true; this.dispatchEvent(new window.Event('pause')); };
    proto.load = function () {};
    proto.canPlayType = function () { return 'probably'; };
    Object.defineProperty(proto, 'currentTime', {
      get() { return this._t || 0; }, set(v) { this._t = Number(v) || 0; }, configurable: true,
    });
    Object.defineProperty(proto, 'duration', {
      get() { return this._dur || 10; }, set(v) { this._dur = Number(v) || 0; }, configurable: true,
    });
    Object.defineProperty(proto, 'readyState', { get() { return 4; }, configurable: true });
    Object.defineProperty(proto, 'ended', { get() { return !!this._ended; }, configurable: true });
    window.MediaRecorder = undefined;
    Object.defineProperty(window.navigator, 'mediaDevices', { value: undefined, configurable: true });
    window.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} });
    window.requestAnimationFrame = fn => setTimeout(fn, 0);
    window.HTMLElement.prototype.scrollIntoView = function () {};
    window.onerror = () => {};
  },
});

function runInPage(code) {
  const s = dom.window.document.createElement('script');
  s.textContent = code;
  dom.window.document.body.appendChild(s);
}

setTimeout(() => {
  try {
    runInPage(`
      window.__bgResult = (function () {
        const out = {};
        DATA = {
          key: 'Test', title: 'Test', version: 2, duration: 4.2,
          phrases: [
            { en: 'one', t0: 0, t1: 1 },
            { en: 'two', t0: 1.2, t1: 2.2 },
            { en: 'three', t0: 2.4, t1: 3.4 }
          ],
          background: {
            audio: 'background.ogg', mime: 'audio/ogg; codecs=opus', duration: 10,
            repeats: 3, pause: 130, entries: [
              { i: 0, rep: 1, t0: 0, t1: 1, t2: 2.3 },
              { i: 0, rep: 2, t0: 2.3, t1: 3.3, t2: 4.6 },
              { i: 0, rep: 3, t0: 4.6, t1: 5.6, t2: 6.9 },
              { i: 1, rep: 1, t0: 6.9, t1: 7.9, t2: 9.2 }
            ]
          }
        };
        state.playing = true; state.auto = true; state.preview = false; state.loop = false;
        state.i = 0; state.rep = 0; state.phase = 'speech';
        audio._t = 0.25;
        bgBlob = new Blob(['x'], { type: 'audio/ogg' });
        bgUrl = 'blob:test';
        bgAudio.src = bgUrl;

        enterBackgroundAudio();
        out.bgMode = backgroundMode;
        out.bgTime = bgAudio.currentTime;
        out.mainPaused = audio._paused;

        bgAudio._t = 7.5;
        bgAudio.dispatchEvent(new Event('timeupdate'));
        out.bgIndex = state.i;
        out.bgRep = state.rep;
        out.heard0 = heardPhrases.has(0);

        leaveBackgroundAudio();
        out.afterMode = backgroundMode;
        out.afterIndex = state.i;
        out.afterRep = state.rep;
        out.afterTime = audio.currentTime;
        out.afterPlaying = state.playing;
        out.bgPaused = bgAudio._paused;

        DATA.background = null;
        state.playing = true; state.i = 1; state.rep = 0; state.phase = 'speech';
        audio._t = 1.5;
        enterBackgroundAudio();
        out.contMode = continuousMode;
        out.contBgMode = backgroundMode;
        leaveContinuousMode();
        out.contLeft = continuousMode;
        out.contIndex = state.i;

        // Ознакомление: отдельный фоновый трек — фраза один раз, пауза 50%
        DATA.preview = {
          audio: 'preview.ogg', mime: 'audio/ogg; codecs=opus', duration: 4,
          repeats: 1, pause: 50, entries: [
            { i: 0, rep: 1, t0: 0, t1: 1, t2: 1.5 },
            { i: 1, rep: 1, t0: 1.5, t1: 2.5, t2: 3 },
            { i: 2, rep: 1, t0: 3, t1: 4, t2: 4 }
          ]
        };
        pvBlob = new Blob(['y'], { type: 'audio/ogg' });
        pvUrl = 'blob:test';
        pvAudio.src = pvUrl;
        heardPhrases = new Set();
        state.preview = true; state.loop = false; state.auto = true;
        state.playing = true; state.i = 0; state.rep = 0; state.phase = 'speech';
        audio._t = 0.4;
        enterBackgroundAudio();
        out.pvMode = backgroundMode;
        out.pvTrack = previewBgMode;
        out.pvTime = pvAudio.currentTime;
        out.pvMainPaused = audio._paused;

        pvAudio._t = 1.8;
        pvAudio.dispatchEvent(new Event('timeupdate'));
        out.pvIndex = state.i;
        out.pvNotHeard = heardPhrases.size === 0;

        leaveBackgroundAudio();
        out.pvAfterMode = backgroundMode;
        out.pvAfterTrack = previewBgMode;
        out.pvAfterIndex = state.i;
        out.pvAfterTime = audio.currentTime;
        out.pvPlaying = state.playing;

        // Старый урок без трека ознакомления — подряд, как раньше
        DATA.preview = null;
        backgroundMode = false; previewBgMode = false; continuousMode = false;
        state.playing = true; state.preview = true; state.i = 1; state.rep = 0;
        audio._t = 1.5;
        enterBackgroundAudio();
        out.pvFallback = continuousMode === true && backgroundMode === false;
        leaveContinuousMode();
        return out;
      })();
    `);

    const r = dom.window.__bgResult;
    const checks = [
      ['background mode starts', r.bgMode === true],
      ['position maps to phrase offset', Math.abs(r.bgTime - 0.25) < 0.01],
      ['main audio paused', r.mainPaused === true],
      ['background moves to next phrase', r.bgIndex === 1 && r.bgRep === 0],
      ['completed phrase marked heard', r.heard0 === true],
      ['return leaves background mode', r.afterMode === false],
      ['return restores phrase', r.afterIndex === 1 && r.afterRep === 0],
      ['return restores position', Math.abs(r.afterTime - 1.8) < 0.01],
      ['return resumes playback', r.afterPlaying === true],
      ['background paused on return', r.bgPaused === true],
      ['lesson without background uses continuous mode', r.contMode === true && r.contBgMode === false],
      ['continuous mode leaves cleanly', r.contLeft === false && r.contIndex === 1],
      ['preview background starts', r.pvMode === true],
      ['preview uses its own track', r.pvTrack === true],
      ['preview position maps to phrase offset', Math.abs(r.pvTime - 0.4) < 0.01],
      ['preview main audio paused', r.pvMainPaused === true],
      ['preview moves to next phrase', r.pvIndex === 1],
      ['preview listens not counted', r.pvNotHeard === true],
      ['preview return leaves background', r.pvAfterMode === false && r.pvAfterTrack === false],
      ['preview return restores phrase', r.pvAfterIndex === 1],
      ['preview return restores position', Math.abs(r.pvAfterTime - 1.5) < 0.01],
      ['preview return resumes playback', r.pvPlaying === true],
      ['old lesson without preview track plays continuously', r.pvFallback === true],
    ];
    const failed = checks.filter(x => !x[1]);
    console.log(JSON.stringify({ result: r, checks: checks.map(x => x[0] + ': ' + (x[1] ? 'ok' : 'FAIL')) }, null, 1));
    process.exit(failed.length ? 1 : 0);
  } catch (e) {
    console.error(e);
    process.exit(1);
  }
}, 700);
