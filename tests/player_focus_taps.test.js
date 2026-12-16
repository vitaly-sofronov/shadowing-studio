const fs = require('fs');
const path = require('path');
const { JSDOM } = require('jsdom');

const html = fs.readFileSync(path.join(__dirname, '..', 'docs', 'player.html'), 'utf8');

const dom = new JSDOM(html, {
  runScripts: 'dangerously',
  url: 'http://127.0.0.1:8770/player.html',
  pretendToBeVisual: true,
  beforeParse(window) {
    window.fetch = async () => ({ ok: false, status: 404, json: async () => ({}), text: async () => '' });
    window.Audio = class {
      constructor() { this.preload = ''; this._src = ''; }
      set src(v) { this._src = v; }
      get src() { return this._src; }
      addEventListener() {}
      play() { return Promise.reject(new Error('no audio')); }
      pause() {}
      removeAttribute() {}
    };
    window.MediaRecorder = undefined;
    Object.defineProperty(window.navigator, 'mediaDevices', { value: undefined, configurable: true });
    window.matchMedia = () => ({
      matches: false, addEventListener() {}, removeEventListener() {},
      addListener() {}, removeListener() {},
    });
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
      window.__runFocusTapsTest = async function () {
        const out = {};
        const wait = ms => new Promise(r => setTimeout(r, ms));
        const dims = { w: 800, h: 400 };
        Object.defineProperty(window, 'innerWidth', { configurable: true, get: () => dims.w });
        Object.defineProperty(window, 'innerHeight', { configurable: true, get: () => dims.h });
        const rotate = (w, h) => { dims.w = w; dims.h = h; landscape.matches = w > h; };

        // Урок для проверок: три фразы, закладки
        DATA = { title: 'Tap test', key: 'tap', duration: 9, marks: [false, false, false], phrases: [
          { en: 'First phrase here.', ru: '', ipa: '', notes: '', t0: 0, t1: 2 },
          { en: 'Second phrase here.', ru: '', ipa: '', notes: '', t0: 2, t1: 4 },
          { en: 'Third phrase here.', ru: '', ipa: '', notes: '', t0: 4, t1: 6 }
        ] };
        state.i = 0;
        loadMarks();
        closeSheet();   // без уроков плеер на старте открывает список — закрываем

        // Заглушки звука и закладок: считаем вызовы playCurrent/stop
        let plays = 0, stops = 0;
        playCurrent = function () { plays++; state.playing = true; };
        stop = function () { stops++; state.playing = false; };
        pushMarks = function () {};

        const mainEl = document.querySelector('main');
        const toast = document.getElementById('focus-toast');
        const ptr = (type, target, x, y, id) => {
          target.dispatchEvent(new PointerEvent(type, {
            bubbles: true, cancelable: true, clientX: x, clientY: y,
            pointerId: id || 1, isPrimary: (id || 1) === 1,
            pointerType: 'touch', button: 0,
          }));
        };
        const tap = (target, x, y) => {
          ptr('pointerdown', target, x, y);
          ptr('pointerup', target, x, y);
        };

        // Концентрация (обычная, без поворота)
        rotate(800, 400);
        setFocus(true);
        out.focusOn = document.body.classList.contains('focus');

        // 1. Одиночный тап по пустому месту — плей (после окна ожидания)
        tap(mainEl, 400, 80);
        out.toastWaitsWindow = !toast.classList.contains('shown');
        await wait(320);
        out.tapPlay = plays === 1 && state.playing === true;
        out.toastPlay = toast.classList.contains('shown')
          && toast.innerHTML.indexOf('<svg') >= 0 && toast.innerHTML.indexOf('polygon') >= 0;

        // 2. Ещё один тап — пауза
        tap(mainEl, 400, 80);
        await wait(320);
        out.tapPause = stops === 1 && state.playing === false;
        out.toastPause = toast.classList.contains('shown') && toast.innerHTML.indexOf('rect') >= 0;

        // 3. Тап по английскому тексту — тоже плей/пауза
        tap(phraseEl, 400, 120);
        await wait(320);
        out.tapText = plays === 2;
        tap(phraseEl, 400, 120);
        await wait(320);
        out.tapTextPause = stops === 2;

        // 4. Двойной тап по тексту — закладка, звук не переключается
        const p0 = plays, s0 = stops;
        tap(phraseEl, 300, 120);
        tap(phraseEl, 302, 121);
        out.dblTextMark = marks[0] === true;
        out.dblTextToast = toast.classList.contains('shown') && toast.innerHTML.indexOf('★') >= 0;
        await wait(320);
        out.dblTextNoPlay = plays === p0 && stops === s0;

        // 5. Браузерные click-события внутри концентрации не дублируют действия
        phraseEl.dispatchEvent(new MouseEvent('click', { bubbles: true }));
        phraseEl.dispatchEvent(new MouseEvent('click', { bubbles: true }));
        out.focusClickIgnored = marks[0] === true;

        // 6. Двойной тап по пустому месту — выход из концентрации без play/pause
        const p1 = plays, s1 = stops;
        tap(mainEl, 400, 80);
        tap(mainEl, 403, 81);
        out.dblEmptyExit = !document.body.classList.contains('focus');
        out.dblEmptyNoPlay = plays === p1 && stops === s1;
        out.toastHideOnExit = !toast.classList.contains('shown');
        await wait(320);

        // 7. Снова в концентрации: долгое нажатие — не тап
        setFocus(true);
        const p2 = plays, s2 = stops;
        ptr('pointerdown', mainEl, 400, 80);
        await wait(460);
        ptr('pointerup', mainEl, 400, 80);
        await wait(320);
        out.longPressNoTap = plays === p2 && stops === s2;

        // 8. Сдвиг пальца — свайп, а не тап
        ptr('pointerdown', mainEl, 400, 80);
        ptr('pointermove', mainEl, 430, 80);
        ptr('pointerup', mainEl, 430, 80);
        await wait(320);
        out.moveNoTap = plays === p2 && stops === s2;

        // 9. Второй палец — не тап
        ptr('pointerdown', mainEl, 400, 80, 1);
        ptr('pointerdown', mainEl, 420, 80, 2);
        ptr('pointerup', mainEl, 400, 80, 1);
        ptr('pointerup', mainEl, 420, 80, 2);
        await wait(320);
        out.multiNoTap = plays === p2 && stops === s2;

        // 10. Касание текста при активном выделении его только снимает
        phraseSel = { node: phraseEl, a: 0, b: 0 };
        tap(phraseEl, 400, 120);
        await wait(320);
        out.selectionNoTap = plays === p2 && stops === s2 && phraseSel === null;

        // 11. Открытая шторка — тапы не работают
        const sheetEl = document.getElementById('sheet');
        sheetEl.classList.add('shown');
        tap(mainEl, 400, 80);
        await wait(320);
        out.sheetNoTap = plays === p2 && stops === s2;
        sheetEl.classList.remove('shown');

        // 12. Свайп по тексту (перелистывание) показывает номер фразы
        slidePhrase(1);
        out.swipeNextToast = toast.classList.contains('shown')
          && toast.innerHTML.indexOf('2 / 3 →') >= 0 && state.i === 1;
        await wait(320);
        slidePhrase(-1);
        out.swipePrevToast = toast.innerHTML.indexOf('← 1 / 3') >= 0 && state.i === 0;
        await wait(320);

        // 13. Отклик сам гаснет
        await wait(950);
        out.toastAutoHide = !toast.classList.contains('shown');

        // 14. В повёрнутом Horizontal focus тапы тоже работают
        state.hFocus = true;
        rotate(400, 800);
        setFocus(false);
        setFocus(true);
        out.rotOn = document.documentElement.classList.contains('rot-focus');
        const p3 = plays;
        tap(mainEl, 100, 700);
        await wait(320);
        out.rotTap = plays === p3 + 1;
        state.hFocus = false;
        setFocus(false);

        // 15. Вне концентрации одиночный тап ничего не меняет
        rotate(800, 400);
        const p4 = plays, s4 = stops;
        tap(mainEl, 400, 80);
        await wait(320);
        out.normalNoTap = plays === p4 && stops === s4;

        // 16. Плашка не перехватывает касания
        const css = window.__srcHtml || '';
        const ti = css.indexOf('.focus-toast {');
        const rule = ti < 0 ? '' : css.slice(ti, css.indexOf('}', ti) + 1);
        out.toastCss = rule.indexOf('pointer-events: none') >= 0
          && rule.indexOf('position: fixed') >= 0;

        const checks = [
          ['single tap on empty area plays', out.focusOn === true && out.tapPlay === true],
          ['play toast shows and waits for the double-tap window',
            out.toastWaitsWindow === true && out.toastPlay === true],
          ['second tap pauses', out.tapPause === true && out.toastPause === true],
          ['tap on the text also toggles play/pause',
            out.tapText === true && out.tapTextPause === true],
          ['double tap on text bookmarks without touching playback',
            out.dblTextMark === true && out.dblTextToast === true && out.dblTextNoPlay === true],
          ['click events do not double-fire inside focus', out.focusClickIgnored === true],
          ['double tap on empty exits focus without touching playback',
            out.dblEmptyExit === true && out.dblEmptyNoPlay === true
            && out.toastHideOnExit === true],
          ['long press is not a tap', out.longPressNoTap === true],
          ['moved press is not a tap', out.moveNoTap === true],
          ['second finger cancels the tap', out.multiNoTap === true],
          ['tap that dismisses selection does not toggle playback',
            out.selectionNoTap === true],
          ['open sheet blocks taps', out.sheetNoTap === true],
          ['swipe shows phrase position toast',
            out.swipeNextToast === true && out.swipePrevToast === true],
          ['toast hides by itself', out.toastAutoHide === true],
          ['taps work in rotated horizontal focus',
            out.rotOn === true && out.rotTap === true],
          ['outside focus a single tap does nothing', out.normalNoTap === true],
          ['toast does not capture touches', out.toastCss === true],
        ];
        out.checks = checks.map(x => x[0] + ': ' + (x[1] ? 'ok' : 'FAIL'));
        out.failedChecks = checks.filter(x => !x[1]).map(x => x[0]);
        return out;
      };
    `);
    dom.window.__srcHtml = html;
    dom.window.__runFocusTapsTest().then(out => {
      console.log(JSON.stringify(out, null, 1));
      process.exit(out.failedChecks && out.failedChecks.length ? 1 : 0);
    }).catch(e => {
      console.error('TEST FAILED:', e && e.stack || e);
      process.exit(1);
    });
  } catch (e) {
    console.error('TEST FAILED:', e && e.stack || e);
    process.exit(1);
  }
}, 300);
