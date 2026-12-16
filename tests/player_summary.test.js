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
      window.__runSummaryTest = async function () {
        const out = {};
        const wait = ms => new Promise(r => setTimeout(r, ms));
        // Вместо IndexedDB — массив в памяти
        dbAll = async () => lessons.slice();
        dbPatch = async (key, patch) => {
          const it = lessons.find(x => x.key === key);
          if (it) { Object.assign(it, patch); if (it.data) Object.assign(it.data, patch); }
        };
        gh.token = '';
        gh.repo = '';
        closeSheet();
        localStorage.removeItem('ss-player:deepseek-key');

        const longSummary = 'This lesson tells a funny wedding story about the best man who '
          + 'accidentally read a shopping list instead of his speech, and how the guests '
          + 'laughed and the evening still ended on a warm, thoughtful note.';
        lessons = [
          { key: 'A', title: 'Alpha', quiz: true, favorite: false, trashed: false, added: 3,
            summary: longSummary,
            data: { phrases: [{en:'a'},{en:'b'},{en:'c'}], marks: [], length_label: 'medium' } },
          { key: 'B', title: 'Beta', quiz: false, favorite: false, trashed: false, added: 2,
            data: { phrases: [{en:'First line.'},{en:'Second line.'}], marks: [], length_label: 'long' } },
          { key: 'C', title: 'Gamma', quiz: false, favorite: false, trashed: false, added: 1,
            data: { phrases: [{en:'Only line.'}], marks: [], duration: 42,
                    summary: 'Short summary stored inside the lesson data.' } },
          { key: 'D', title: 'Delta', quiz: false, favorite: false, trashed: false, added: 1,
            data: { phrases: [{en:'Delta line.'}], marks: [], duration: 65 } },
        ];
        refreshLessons();

        const info = document.getElementById('menu-info');
        const meta = document.getElementById('menu-meta');
        const sumEl = document.getElementById('menu-summary');
        const genBtn = document.getElementById('menu-gen');
        const hint = document.getElementById('menu-gen-hint');
        const sheetNote = document.getElementById('sheet-note');

        // Урок с summary: метаданные над пунктами + полный текст без обрезки
        openLessonMenu('A');
        await wait(30);
        out.infoShown = !info.hidden;
        out.metaText = meta.textContent;
        out.summaryFull = sumEl.textContent === longSummary && !sumEl.hidden;
        out.buttonHiddenWithSummary = genBtn.hidden;
        out.menuItemsKeep = Array.from(document.querySelectorAll('#menu-list .menu-item'))
          .map(x => x.querySelector('.m-name').textContent).join('|');

        // summary из lesson.json (data.summary) тоже показывается
        openLessonMenu('C');
        await wait(20);
        out.dataSummary = sumEl.textContent === 'Short summary stored inside the lesson data.'
          && !sumEl.hidden && genBtn.hidden;

        // Урок без summary: метаданные есть, описания нет — кнопка Generate summary
        openLessonMenu('B');
        await wait(20);
        out.metaNoSummary = meta.textContent;
        out.noSummaryUi = sumEl.hidden && !genBtn.hidden;
        out.noKeyDisabled = genBtn.disabled === true && !hint.hidden
          && genBtn.textContent === 'Generate summary';

        // Ключ DeepSeek есть — кнопка активна, подсказка про ключ скрыта
        localStorage.setItem('ss-player:deepseek-key', 'sk-test');
        renderMenuInfo();
        out.keyEnabled = genBtn.disabled === false && hint.hidden;

        // Генерация описания через DeepSeek
        let asked = null;
        dictAsk = async (system, user) => {
          asked = { system: system, user: user };
          return { summary: '  A newly   generated summary about two lines.  ' };
        };
        genBtn.click();
        out.busyState = genBtn.disabled === true && genBtn.textContent === 'Generating…';
        await wait(30);
        out.genSavedLocal = lessons.find(x => x.key === 'B').summary
          === 'A newly generated summary about two lines.';
        out.genShown = !sumEl.hidden
          && sumEl.textContent === 'A newly generated summary about two lines.'
          && genBtn.hidden;
        out.askedUser = !!asked && asked.user.indexOf('Lesson title: Beta') >= 0
          && asked.user.indexOf('1. First line.') >= 0 && asked.user.indexOf('2. Second line.') >= 0;
        out.askedSystemJson = !!asked && asked.system.indexOf('{"summary"') >= 0;
        out.savedOnDeviceNote = sheetNote.textContent.indexOf('Saved on this device') >= 0;

        // Запись summary в lessons.json на GitHub (с заглушками GitHub-функций)
        gh.token = 'tok';
        gh.repo = 'user/repo';
        ghReadManifest = async () => ({ version: 1, lessons: [
          { key: 'D', title: 'Delta', file: 'Delta.lesson', summary: 'Old summary' },
        ] });
        let putArg = null;
        ghPutFile = async (name, bytes, message) => {
          putArg = { name: name, text: new TextDecoder().decode(bytes), message: message };
        };
        await pushLessonSummary('D', 'Fresh summary for Delta');
        out.pushName = putArg && putArg.name === 'lessons.json';
        out.pushSummary = !!putArg && JSON.parse(putArg.text).lessons[0].summary
          === 'Fresh summary for Delta';
        out.pushNote = sheetNote.textContent === 'Summary saved';

        // Ошибка DeepSeek: кнопка возвращается, текст ошибки в подсказке
        gh.token = '';
        gh.repo = '';
        openLessonMenu('D');
        await wait(20);
        dictAsk = async () => { throw new Error('DeepSeek is down'); };
        genBtn.click();
        await wait(30);
        out.errButtonBack = genBtn.disabled === false && genBtn.textContent === 'Generate summary'
          && !genBtn.hidden;
        out.errNote = sheetNote.textContent.indexOf('Could not generate summary') >= 0
          && sheetNote.textContent.indexOf('DeepSeek is down') >= 0;
        out.errNotSaved = !lessons.find(x => x.key === 'D').summary;

        // Меню папки — без карточки урока
        folders = [{ id: 'f1', name: 'Basics', color: '' }];
        openFolderMenu('f1');
        await wait(20);
        out.folderNoInfo = info.hidden === true;
        out.folderMenuItems = Array.from(document.querySelectorAll('#menu-list .menu-item'))
          .map(x => x.querySelector('.m-name').textContent).join('|');

        // Вёрстка: описание без обрезки строк (без line-clamp / многоточия)
        const src = window.__srcHtml || '';
        const si = src.indexOf('.menu-summary {');
        const rule = si < 0 ? '' : src.slice(si, src.indexOf('}', si) + 1);
        out.cssNoClamp = rule.indexOf('line-clamp') < 0 && rule.indexOf('ellipsis') < 0
          && rule.indexOf('border-left') >= 0;
        out.cssInfoHidden = src.indexOf('.menu-info[hidden]') >= 0
          || src.indexOf('[hidden] { display: none !important; }') >= 0;

        const checks = [
          ['lesson menu shows meta and full summary', out.infoShown === true
            && out.metaText === 'MEDIUM · 3 phrases · Practice'
            && out.summaryFull === true && out.buttonHiddenWithSummary === true],
          ['menu actions stay the same', out.menuItemsKeep === 'Preview text|Move to folder…|Move to bin'],
          ['summary from lesson data is shown', out.dataSummary === true],
          ['missing summary shows the generate button', out.noSummaryUi === true],
          ['meta line for a lesson without summary',
            out.metaNoSummary === 'LONG · 2 phrases'],
          ['no DeepSeek key disables generation with a hint',
            out.noKeyDisabled === true && out.keyEnabled === true],
          ['generation asks DeepSeek with title and phrases',
            out.askedUser === true && out.askedSystemJson === true],
          ['generation shows busy state',
            out.busyState === true],
          ['generated summary is saved locally and shown',
            out.genSavedLocal === true && out.genShown === true],
          ['generation without token notes local save',
            out.savedOnDeviceNote === true],
          ['summary is written into the lessons manifest',
            out.pushName === true && out.pushSummary === true && out.pushNote === true],
          ['DeepSeek error restores the button and reports it',
            out.errButtonBack === true && out.errNote === true && out.errNotSaved === true],
          ['folder menu has no lesson card',
            out.folderNoInfo === true && out.folderMenuItems === 'Rename folder|Color|Delete folder'],
          ['summary css matches the quote style without truncation',
            out.cssNoClamp === true && out.cssInfoHidden === true],
        ];
        out.checks = checks.map(x => x[0] + ': ' + (x[1] ? 'ok' : 'FAIL'));
        out.failedChecks = checks.filter(x => !x[1]).map(x => x[0]);
        return out;
      };
    `);
    dom.window.__srcHtml = html;
    dom.window.__runSummaryTest().then(out => {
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
