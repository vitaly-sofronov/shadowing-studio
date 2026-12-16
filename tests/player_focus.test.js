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
      window.__runFocusTest = async function () {
        const out = {};
        const wait = ms => new Promise(r => setTimeout(r, ms));
        const dims = { w: 800, h: 400 };
        Object.defineProperty(window, 'innerWidth', { configurable: true, get: () => dims.w });
        Object.defineProperty(window, 'innerHeight', { configurable: true, get: () => dims.h });
        const rotate = (w, h) => {
          dims.w = w; dims.h = h;
          landscape.matches = w > h;
        };
        const root = document.documentElement;
        const isFocus = () => document.body.classList.contains('focus');
        const isRot = () => root.classList.contains('rot-focus');
        const isCcw = () => root.classList.contains('rot-ccw');
        const cssRule = sel => {
          const src = window.__srcHtml || '';
          const i = src.indexOf(sel);
          return i < 0 ? '' : src.slice(i, src.indexOf('}', i) + 1);
        };

        // Новая настройка и стрелки есть в шторке настроек
        const hf = document.getElementById('h-focus');
        const cwBtn = document.getElementById('h-focus-cw');
        const ccwBtn = document.getElementById('h-focus-ccw');
        out.controlsExist = !!hf && !!cwBtn && !!ccwBtn;
        out.arrowIcons = document.querySelectorAll('#h-focus-cw svg, #h-focus-ccw svg').length;
        out.defaultOff = state.hFocus === false && state.hFocusDir === 'cw';

        // По умолчанию (кнопка выключена) всё как раньше: поворот вид не крутит
        state.autoFocus = false;
        rotate(800, 400);
        setFocus(true);
        out.plainLandscape = isFocus() && !isRot();
        rotate(400, 800);
        autoFocusOnRotate();
        out.plainPortrait = isFocus() && !isRot();
        setFocus(false);
        out.plainExit = !isFocus() && !isRot();

        // Включаем «Horizontal focus» кнопкой в настройках
        hf.click();
        out.btnOn = state.hFocus === true && hf.classList.contains('on')
          && hf.getAttribute('aria-pressed') === 'true';
        out.cwSelected = cwBtn.classList.contains('on')
          && cwBtn.getAttribute('aria-pressed') === 'true'
          && !ccwBtn.classList.contains('on');

        // Вход в концентрацию в вертикальном положении — сразу горизонтальный вид
        rotate(400, 800);
        setFocus(true);
        out.portraitEntryRot = isFocus() && isRot() && !isCcw();
        out.rotDims = root.style.getPropertyValue('--rot-w') === '800px'
          && root.style.getPropertyValue('--rot-h') === '400px';
        // На время смены вида переходы выключены, после — возвращаются
        out.switchOn = root.classList.contains('rot-switching');
        await wait(30);
        out.switchOff = !root.classList.contains('rot-switching');

        // Горизонтальный вид в вертикали: размеры и координаты — в системе плеера
        out.uiSize = uiW() + 'x' + uiH();
        const pCw = uiPt(80, 250);
        out.uiPtCw = pCw.x + ',' + pCw.y;

        // Телефон повернули в горизонталь — раскладка обычная, режим остался
        rotate(800, 400);
        autoFocusOnRotate();
        out.landscapeStill = isFocus() && !isRot();
        // И обратно в вертикаль — снова тот же горизонтальный вид
        rotate(400, 800);
        autoFocusOnRotate();
        out.portraitAgain = isFocus() && isRot() && !isCcw();

        // Стрелка «против часовой» меняет направление поворота
        ccwBtn.click();
        out.ccwOn = state.hFocusDir === 'ccw' && isRot() && isCcw();
        out.ccwSelected = ccwBtn.classList.contains('on')
          && ccwBtn.getAttribute('aria-pressed') === 'true'
          && !cwBtn.classList.contains('on');
        const pCcw = uiPt(80, 250);
        out.uiPtCcw = pCcw.x + ',' + pCcw.y;
        out.uiSizeCcw = uiW() + 'x' + uiH();
        // Обратно по часовой
        cwBtn.click();
        out.cwAgain = state.hFocus === true && state.hFocusDir === 'cw' && isRot() && !isCcw();
        ccwBtn.click();   // оставляем «против часовой» для проверки сохранения

        // Настройка и направление сохраняются между запусками
        const saved = JSON.parse(localStorage.getItem('ss-player:settings') || '{}');
        out.persist = saved.hFocus === true && saved.hFocusDir === 'ccw';

        // Выход из концентрации (два пальца / двойной тап) снимает поворот
        setFocus(false);
        out.exitClean = !isFocus() && !isRot() && !isCcw()
          && root.style.getPropertyValue('--rot-w') === '';

        // Авто-концентрация как раньше: вертикаль выключает, горизонталь включает
        state.autoFocus = true;
        rotate(400, 800);
        autoFocusOnRotate();
        out.autoPortraitOff = !isFocus() && !isRot();
        rotate(800, 400);
        autoFocusOnRotate();
        out.autoLandscapeOn = isFocus() && !isRot();
        rotate(400, 800);
        autoFocusOnRotate();
        out.autoPortraitExit = !isFocus() && !isRot();
        state.autoFocus = false;

        // Выключили кнопку — вертикаль снова без поворота
        rotate(400, 800);
        hf.click();
        out.btnOff = state.hFocus === false && !hf.classList.contains('on');
        setFocus(true);
        out.offNoRot = isFocus() && !isRot();
        setFocus(false);

        // CSS: направления поворота, поля и центрирование текста с подписями
        out.cssCw = cssRule('html.rot-focus {').indexOf('rotate(90deg)') >= 0;
        out.cssCcw = cssRule('html.rot-focus.rot-ccw {').indexOf('rotate(-90deg)') >= 0;
        out.cssPad = cssRule('html.rot-focus body.focus main {').indexOf('padding: 4vw 5vh') >= 0;
        out.cssSubs = cssRule('body.focus .sub {').indexOf('--focus-k') >= 0
          && cssRule('body.focus .sub.ipa {').indexOf('--focus-k') >= 0
          && cssRule('body.focus .sub.notes {').indexOf('--focus-k') >= 0;
        // В повёрнутом виде свайп фразы идёт по физической вертикали — браузеру его не отдаём
        out.cssTouch = cssRule('html.rot-focus, html.rot-focus body,').indexOf('touch-action: none') >= 0;

        // Чтение сохранённых настроек
        localStorage.setItem('ss-player:settings', JSON.stringify({ hFocus: true, hFocusDir: 'ccw' }));
        load();
        out.loadSaved = state.hFocus === true && state.hFocusDir === 'ccw';

        const checks = [
          ['settings have the toggle and two arrow buttons',
            out.controlsExist === true && out.arrowIcons === 2],
          ['horizontal focus is off by default',
            out.defaultOff === true && out.plainLandscape === true
            && out.plainPortrait === true && out.plainExit === true],
          ['settings button turns horizontal focus on',
            out.btnOn === true && out.cwSelected === true],
          ['portrait focus enters the rotated landscape view',
            out.portraitEntryRot === true],
          ['rotated view swaps sides to landscape',
            out.rotDims === true && out.uiSize === '800x400'],
          ['orientation switch runs without transitions',
            out.switchOn === true && out.switchOff === true],
          ['pointer coordinates map clockwise',
            out.uiPtCw === '250,320'],
          ['phone rotation keeps focus and horizontal layout',
            out.landscapeStill === true && out.portraitAgain === true],
          ['counterclockwise arrow turns the other way',
            out.ccwOn === true && out.ccwSelected === true
            && out.uiPtCcw === '550,80' && out.uiSizeCcw === '800x400'],
          ['clockwise arrow switches back', out.cwAgain === true],
          ['focus setting and direction are saved',
            out.persist === true && out.loadSaved === true],
          ['manual exit cleans rotation and classes', out.exitClean === true],
          ['auto-focus still exits in portrait when its setting is on',
            out.autoPortraitOff === true && out.autoLandscapeOn === true
            && out.autoPortraitExit === true],
          ['turning the setting off stops rotation',
            out.btnOff === true && out.offNoRot === true],
          ['css rotates both ways and keeps subs aligned',
            out.cssCw === true && out.cssCcw === true
            && out.cssPad === true && out.cssSubs === true],
          ['rotated view keeps touch gestures for the player', out.cssTouch === true],
        ];
        out.checks = checks.map(x => x[0] + ': ' + (x[1] ? 'ok' : 'FAIL'));
        out.failedChecks = checks.filter(x => !x[1]).map(x => x[0]);
        return out;
      };
    `);
    dom.window.__srcHtml = html;
    dom.window.__runFocusTest().then(out => {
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
