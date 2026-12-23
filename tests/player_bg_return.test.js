// Возврат с заблокированного экрана не должен захватывать следующую фразу.
// В реальных уроках фоновые фразы длиннее чистых (там остаётся тишина синтеза),
// поэтому позицию возврата нужно зажимать по чистым границам, а возврат во
// время вклеенной паузы — оставлять паузой.
const fs = require('fs');
const path = require('path');
const { JSDOM } = require('jsdom');

const html = fs.readFileSync(path.join(__dirname, '..', 'docs', 'player.html'), 'utf8');

const dom = new JSDOM(html, {
  runScripts: 'dangerously',
  url: 'http://127.0.0.1:8767/player.html',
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
      window.__bgFix = (function () {
        const out = {};
        DATA = {
          key: 'Test', title: 'Test', version: 2, duration: 3.24,
          phrases: [
            { en: 'one', t0: 0, t1: 1 },
            { en: 'two', t0: 1.12, t1: 2.12 },
            { en: 'three', t0: 2.24, t1: 3.24 }
          ],
          background: {
            audio: 'background.ogg', mime: 'audio/ogg; codecs=opus', duration: 16,
            repeats: 3, pause: 100, entries: [
              { i: 0, rep: 1, t0: 0, t1: 1.2, t2: 2.5 },
              { i: 0, rep: 2, t0: 2.5, t1: 3.7, t2: 5.0 },
              { i: 0, rep: 3, t0: 5.0, t1: 6.2, t2: 7.5 },
              { i: 1, rep: 1, t0: 7.5, t1: 8.7, t2: 10.0 },
              { i: 1, rep: 2, t0: 10.0, t1: 11.2, t2: 12.0 },
              { i: 1, rep: 3, t0: 12.0, t1: 13.2, t2: 14.0 },
              { i: 2, rep: 1, t0: 14.0, t1: 15.2, t2: 16.0 }
            ]
          }
        };
        audio._dur = 6;   // silenceAt() = 6 - 0.35 = 5.65
        bgBlob = new Blob(['x'], { type: 'audio/ogg' });
        bgUrl = 'blob:test';
        bgAudio.src = bgUrl;
        state.auto = true; state.preview = false; state.loop = false;
        state.repeats = 3; state.pause = 100; state.speed = 1;

        // 1. Возврат во время вклеенной паузы: остаёмся в паузе, в речь не играем
        state.playing = true; state.i = 0; state.rep = 0; state.phase = 'speech';
        audio._t = 0.3;
        heardPhrases = new Set();
        enterBackgroundAudio();
        out.bgTime1 = bgAudio.currentTime;
        bgAudio._t = 1.7;
        leaveBackgroundAudio();
        out.p1Mode = backgroundMode;
        out.p1Phase = state.phase;
        out.p1Index = state.i;
        out.p1Rep = state.rep;
        out.p1Time = audio.currentTime;
        out.p1Playing = state.playing;
        out.p1PauseLeft = Math.round((state.pauseUntil - performance.now()) / 10) / 100;
        out.p1Heard = heardPhrases.has(0);
        out.p1BgPaused = bgAudio._paused;

        // 2. Возврат в конце фоновой фразы (длиннее чистой): не залезаем в следующую
        continuousMode = false; backgroundMode = false; previewBgMode = false;
        state.playing = true; state.i = 0; state.rep = 0; state.phase = 'speech';
        audio._t = 0.2;
        enterBackgroundAudio();
        bgAudio._t = 1.15;
        leaveBackgroundAudio();
        out.p2Phase = state.phase;
        out.p2Index = state.i;
        out.p2Rep = state.rep;
        out.p2Time = audio.currentTime;
        out.p2Playing = state.playing;
        out.p2Silence = silenceAt();

        // 3. Возврат в середине речи: позиция в пределах чистых границ фразы
        continuousMode = false; backgroundMode = false; previewBgMode = false;
        state.playing = true; state.i = 1; state.rep = 0; state.phase = 'speech';
        audio._t = 1.2;
        enterBackgroundAudio();
        out.bgTime3 = bgAudio.currentTime;
        bgAudio._t = 7.9;
        leaveBackgroundAudio();
        out.p3Index = state.i;
        out.p3Rep = state.rep;
        out.p3Phase = state.phase;
        out.p3Time = audio.currentTime;
        out.p3Playing = state.playing;

        // 4. Уход в фон во время паузы: продолжаем паузу с того же места
        continuousMode = false; backgroundMode = false; previewBgMode = false;
        state.playing = true; state.i = 0; state.rep = 1; state.phase = 'pause';
        state.pauseUntil = performance.now() + 600;
        enterBackgroundAudio();
        out.bgTime4 = bgAudio.currentTime;
        leaveBackgroundAudio();

        // 5. Запасной путь (фоновый трек не заиграл): позиция зажата концом фразы
        continuousMode = false; backgroundMode = false; previewBgMode = false;
        state.playing = true; state.i = 0; state.rep = 0; state.phase = 'speech';
        audio._t = 0.1;
        enterBackgroundAudio();
        bgAudio._t = 4.5;
        bgAudio.dispatchEvent(new Event('error'));
        out.fbgMode = backgroundMode;
        out.fbgContinuous = continuousMode;
        out.fbgIndex = state.i;
        out.fbgRep = state.rep;
        out.fbgTime = audio.currentTime;
        return out;
      })();
    `);

    const r = dom.window.__bgFix;
    const nextStart = 1.12;
    const checks = [
      ['entering background mid-speech maps to bg time', Math.abs(r.bgTime1 - 0.3) < 0.01],
      ['return during baked pause stays in pause', r.p1Phase === 'pause' && r.p1Mode === false],
      ['return during baked pause keeps phrase', r.p1Index === 0 && r.p1Rep === 0],
      ['return during baked pause does not play speech', r.p1Time === r.p2Silence],
      ['return during baked pause silences the main track', r.p1Time === 5.65],
      ['return during baked pause keeps remaining time', Math.abs(r.p1PauseLeft - 0.8) < 0.06],
      ['return during baked pause keeps playing', r.p1Playing === true],
      ['return during baked pause marks phrase heard', r.p1Heard === true],
      ['return during baked pause pauses bg track', r.p1BgPaused === true],
      ['return at the end of longer bg phrase goes to pause', r.p2Phase === 'pause'],
      ['return at the end does not land in the next phrase', !(r.p2Time > nextStart - 0.001 && r.p2Time < 2.12)],
      ['return at the end jumps to silence', r.p2Time === r.p2Silence],
      ['return at the end keeps phrase and rep', r.p2Index === 0 && r.p2Rep === 0],
      ['return at the end keeps playing', r.p2Playing === true],
      ['mid-speech enter maps to entry start plus offset', Math.abs(r.bgTime3 - 7.58) < 0.02],
      ['mid-speech return restores phrase', r.p3Index === 1 && r.p3Rep === 0],
      ['mid-speech return stays in speech', r.p3Phase === 'speech'],
      ['mid-speech return position within clean phrase', Math.abs(r.p3Time - 1.52) < 0.02],
      ['mid-speech return is before next phrase', r.p3Time <= 2.12],
      ['mid-speech return keeps playing', r.p3Playing === true],
      ['enter during pause continues remaining pause', Math.abs(r.bgTime4 - 4.1) < 0.08],
      ['fallback leaves background mode and plays continuously', r.fbgMode === false && r.fbgContinuous === true],
      ['fallback keeps phrase and rep', r.fbgIndex === 0 && r.fbgRep === 1],
      ['fallback position clamped to phrase end', Math.abs(r.fbgTime - 1.0) < 0.01],
    ];
    const failed = checks.filter(x => !x[1]);
    console.log(JSON.stringify({ result: r, checks: checks.map(x => x[0] + ': ' + (x[1] ? 'ok' : 'FAIL')) }, null, 1));
    process.exit(failed.length ? 1 : 0);
  } catch (e) {
    console.error(e);
    process.exit(1);
  }
}, 700);
