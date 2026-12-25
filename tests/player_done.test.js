// Уведомление о завершении урока и зачёт «Times listened» появляются только
// в самом конце: после последнего повтора и последней паузы последней фразы,
// а не в момент, когда впервые прозвучала последняя недостающая фраза.
const fs = require('fs');
const path = require('path');
const { JSDOM } = require('jsdom');

const html = fs.readFileSync(path.join(__dirname, '..', 'docs', 'player.html'), 'utf8');

const dom = new JSDOM(html, {
  runScripts: 'dangerously',
  url: 'http://127.0.0.1:8768/player.html',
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
      window.__doneResult = (function () {
        const out = {};
        const pop = document.getElementById('done-pop');
        const resetPopup = () => { pop.hidden = true; pop.classList.remove('show'); };
        const popupShown = () => pop.hidden === false && pop.classList.contains('show');
        DATA = {
          key: 'Test', title: 'Test', version: 2, duration: 2.12,
          phrases: [
            { en: 'one', t0: 0, t1: 1 },
            { en: 'two', t0: 1.12, t1: 2.12 }
          ],
          background: {
            audio: 'background.ogg', mime: 'audio/ogg; codecs=opus', duration: 4.3,
            repeats: 1, pause: 100, entries: [
              { i: 0, rep: 1, t0: 0, t1: 1.12, t2: 2.15 },
              { i: 1, rep: 1, t0: 2.15, t1: 3.27, t2: 4.3 }
            ]
          }
        };
        audio._dur = 6;
        bgBlob = new Blob(['x'], { type: 'audio/ogg' });
        bgUrl = 'blob:test';
        bgAudio.src = bgUrl;
        bgAudio._dur = 4.3;
        plays = {};
        playsPending = {};
        heardPhrases = new Set();
        continuousMode = false; backgroundMode = false; previewBgMode = false;
        state.playing = false; state.preview = false; state.loop = false; state.auto = true;
        state.speed = 1; state.repeats = 1; state.pause = 100; state.i = 0; state.rep = 0;
        state.phase = 'speech';
        resetPopup();

        // 1. Фразы отмечаются по мере прослушивания, но зачёта и попапа ещё нет
        markHeard(0);
        out.h1Size = heardPhrases.size;
        out.h1Plays = playCount('Test');
        out.h1Popup = popupShown();
        markHeard(1);
        out.h2Size = heardPhrases.size;
        out.h2Plays = playCount('Test');
        out.h2Popup = popupShown();

        // 2. Конец урока (последняя фраза, повторы и пауза позади) — зачёт и попап
        state.playing = true; state.i = 1; state.rep = 0; state.phase = 'speech';
        afterPause();
        out.endPlays = playCount('Test');
        out.endPopup = popupShown();
        out.endHeard = heardPhrases.size;
        out.endPlaying = state.playing;
        resetPopup();

        // 3. Конец последней фразы, но не все фразы слышали — зачёта нет
        heardPhrases = new Set();
        markHeard(0);
        state.playing = true; state.i = 1; state.rep = 0; state.phase = 'speech';
        afterPause();
        out.partialPlays = playCount('Test');
        out.partialPopup = popupShown();
        out.partialHeard = heardPhrases.size;

        // 4. Ручной режим: остановка на средней фразе — не конец урока
        heardPhrases = new Set();
        markHeard(0); markHeard(1);
        state.auto = false;
        state.playing = true; state.i = 0; state.rep = 0; state.phase = 'speech';
        afterPause();
        out.midPlays = playCount('Test');
        out.midPopup = popupShown();
        out.midHeard = heardPhrases.size;

        // 4b. Ручной режим: конец последней фразы — конец урока
        state.playing = true; state.i = 1; state.rep = 0; state.phase = 'speech';
        afterPause();
        out.manualEndPlays = playCount('Test');
        out.manualEndPopup = popupShown();
        out.manualEndHeard = heardPhrases.size;
        resetPopup();
        state.auto = true;

        // 5. Заблокированный экран: фоновый трек доиграл — зачёт в самом конце
        heardPhrases = new Set();
        state.playing = true; state.i = 0; state.rep = 0; state.phase = 'speech';
        enterBackgroundAudio();
        bgAudio._t = 4.3;
        bgAudio.dispatchEvent(new Event('ended'));
        out.bgPlays = playCount('Test');
        out.bgPopup = popupShown();
        out.bgHeard = heardPhrases.size;
        out.bgPlaying = state.playing;
        backgroundMode = false; previewBgMode = false;
        resetPopup();

        // 6. Ознакомление не засчитывается и попап не показывает
        heardPhrases = new Set();
        markHeard(0); markHeard(1);
        state.preview = true;
        state.playing = true; state.i = 1; state.rep = 0; state.phase = 'speech';
        afterPause();
        out.pvPlays = playCount('Test');
        out.pvPopup = popupShown();
        out.pvHeard = heardPhrases.size;
        finishLesson();
        out.pvDirectPlays = playCount('Test');
        state.preview = false;

        // 7. Запасной режим (подряд до конца файла): конец файла — конец урока
        state.playing = true; state.phase = 'speech';
        continuousMode = true;
        audio.dispatchEvent(new Event('ended'));
        out.contPlays = playCount('Test');
        out.contPopup = popupShown();
        out.contHeard = heardPhrases.size;
        continuousMode = false;
        return out;
      })();
    `);

    const r = dom.window.__doneResult;
    const checks = [
      ['heard phrase is remembered', r.h1Size === 1],
      ['heard phrase does not credit yet', r.h1Plays === 0 && r.h1Popup === false],
      ['all phrases heard still no popup at speech end', r.h2Size === 2 && r.h2Plays === 0 && r.h2Popup === false],
      ['lesson end credits the listen', r.endPlays === 1],
      ['lesson end shows the popup', r.endPopup === true],
      ['lesson end resets progress', r.endHeard === 0],
      ['lesson end stops playback', r.endPlaying === false],
      ['not all phrases heard — no credit at the end', r.partialPlays === 1 && r.partialPopup === false && r.partialHeard === 1],
      ['manual mode middle phrase is not lesson end', r.midPlays === 1 && r.midPopup === false && r.midHeard === 2],
      ['manual mode last phrase is lesson end', r.manualEndPlays === 2 && r.manualEndPopup === true && r.manualEndHeard === 0],
      ['background track end credits the listen', r.bgPlays === 3],
      ['background track end shows the popup', r.bgPopup === true],
      ['background track end resets progress', r.bgHeard === 0],
      ['background track end stops playback', r.bgPlaying === false],
      ['preview never credits or shows popup', r.pvPlays === 3 && r.pvPopup === false && r.pvHeard === 2 && r.pvDirectPlays === 3],
      ['continuous fallback end credits the listen', r.contPlays === 4 && r.contPopup === true && r.contHeard === 0],
    ];
    const failed = checks.filter(x => !x[1]);
    console.log(JSON.stringify({ result: r, checks: checks.map(x => x[0] + ': ' + (x[1] ? 'ok' : 'FAIL')) }, null, 1));
    process.exit(failed.length ? 1 : 0);
  } catch (e) {
    console.error(e);
    process.exit(1);
  }
}, 700);
