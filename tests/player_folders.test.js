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
      window.__runFoldersTest = async function () {
        const out = {};
        const wait = ms => new Promise(r => setTimeout(r, ms));
        // Вместо IndexedDB — массив в памяти: проверяем логику папок, не хранилище
        dbAll = async () => lessons.slice();
        dbPatch = async (key, patch) => {
          const it = lessons.find(x => x.key === key);
          if (it) Object.assign(it, patch);
        };
        // Без токена папки живут локально
        gh.token = '';
        gh.repo = '';
        localStorage.removeItem('ss-player:folders');

        lessons = [
          { key:'A', title:'Alpha', favorite:false, trashed:false, added:2, folder:'',
            data:{ phrases:[], marks:[] }, file:'Alpha.lesson' },
          { key:'B', title:'Beta', favorite:false, trashed:false, added:1, folder:'',
            data:{ phrases:[], marks:[] }, file:'Beta.lesson' },
        ];
        folders = [];
        folderFilter = '';
        refreshLessons();
        out.chipsEmpty = Array.from(document.querySelectorAll('#folders .folder-chip')).map(x => x.textContent);

        // Создание папки через «+»
        newFolderFromChips();
        await wait(20);
        out.promptOpen = document.getElementById('prompt-sheet').classList.contains('shown');
        document.getElementById('prompt-input').value = 'Basics';
        document.getElementById('prompt-ok').click();
        await wait(20);
        out.folderCount = folders.length;
        out.folderName = folders[0] && folders[0].name;
        out.chipsAfterCreate = Array.from(document.querySelectorAll('#folders .folder-chip')).map(x => x.textContent);
        out.filterAfterCreate = folderFilter === (folders[0] && folders[0].id);

        // Перемещение урока в папку
        const fid = folders[0].id;
        await setLessonFolder('B', fid);
        out.bFolder = lessons.find(x => x.key === 'B').folder === fid;
        out.visibleInFolder = Array.from(document.querySelectorAll('#lessons .lesson .mover')).map(x => x.textContent);

        // Все уроки в папке — чип «Unfiled» пропадает
        await setLessonFolder('A', fid);
        out.noUnfiled = !Array.from(document.querySelectorAll('#folders .folder-chip'))
          .some(x => x.textContent === 'Unfiled');

        // Долгое нажатие на чип: меню папки
        const chip = Array.from(document.querySelectorAll('#folders .folder-chip'))
          .find(x => x.textContent === 'Basics');
        const pev = new window.Event('pointerdown', { bubbles: true });
        pev.clientX = 10; pev.clientY = 10;
        chip.dispatchEvent(pev);
        await wait(600);
        out.chipHoldMenu = document.getElementById('menu-title').textContent;
        closeMenuSheet();
        await wait(20);

        // Меню урока → Move to folder: текущая папка с галочкой
        folderFilter = '';
        refreshLessons();
        openLessonMenu('A');
        await wait(20);
        out.menuOpen = document.getElementById('menu-sheet').classList.contains('shown');
        out.menuTitle = document.getElementById('menu-title').textContent;
        out.menuItems = Array.from(document.querySelectorAll('#menu-list .menu-item')).map(x => x.textContent);
        const moveBtn = Array.from(document.querySelectorAll('#menu-list .menu-item'))
          .find(b => b.textContent.indexOf('Move to folder') >= 0);
        moveBtn.click();
        await wait(20);
        out.moveItems = Array.from(document.querySelectorAll('#menu-list .menu-item')).map(x => x.textContent);
        out.moveChecked = !!document.querySelector('#menu-list .menu-item .m-check');

        // «No folder» убирает урок из папки
        const noFolder = Array.from(document.querySelectorAll('#menu-list .menu-item'))
          .find(b => b.textContent === 'No folder');
        noFolder.click();
        await wait(30);
        out.aUnfiled = lessons.find(x => x.key === 'A').folder === '';

        // Переименование папки
        openFolderMenu(fid);
        await wait(20);
        out.folderMenu = Array.from(document.querySelectorAll('#menu-list .menu-item')).map(x => x.textContent);
        Array.from(document.querySelectorAll('#menu-list .menu-item'))
          .find(b => b.textContent === 'Rename folder').click();
        await wait(20);
        document.getElementById('prompt-input').value = 'Travel';
        document.getElementById('prompt-ok').click();
        await wait(20);
        out.renamed = folders[0].name;

        // Удаление: уроки остаются, фильтр сбрасывается, чип исчезает
        folderFilter = fid;
        refreshLessons();
        deleteFolder(fid);
        await wait(20);
        out.foldersAfterDelete = folders.length;
        out.filterAfterDelete = folderFilter === '';
        refreshLessons();
        out.allVisible = document.querySelectorAll('#lessons .lesson').length;
        out.chipsAfterDelete = Array.from(document.querySelectorAll('#folders .folder-chip')).map(x => x.textContent);

        // Список папок переживает перезагрузку страницы
        out.savedFolders = JSON.parse(localStorage.getItem('ss-player:folders') || '[]').length;

        const checks = [
          ['empty list shows All and +',
            JSON.stringify(out.chipsEmpty) === JSON.stringify(['All', '+'])],
          ['folder created', out.folderCount === 1 && out.folderName === 'Basics'],
          ['chips have no Unfiled group',
            JSON.stringify(out.chipsAfterCreate) === JSON.stringify(['All', 'Basics', '+'])],
          ['new folder selected', out.filterAfterCreate === true],
          ['lesson moved to folder', out.bFolder === true],
          ['folder filter shows only its lesson',
            JSON.stringify(out.visibleInFolder) === JSON.stringify(['Beta'])],
          ['no Unfiled chip', out.noUnfiled === true],
          ['long-press opens folder menu', out.chipHoldMenu === 'Basics'],
          ['lesson menu opens', out.menuOpen === true && out.menuTitle === 'Alpha'],
          ['move menu lists folders',
            out.moveItems.indexOf('New folder…') >= 0
            && out.moveItems.some(x => x.indexOf('Basics') === 0)],
          ['current folder checked', out.moveChecked === true],
          ['no folder clears assignment', out.aUnfiled === true],
          ['folder menu offers rename and delete',
            out.folderMenu.join('|') === 'Rename folder|Delete folder'],
          ['folder renamed', out.renamed === 'Travel'],
          ['folder deleted', out.foldersAfterDelete === 0 && out.filterAfterDelete === true],
          ['all lessons stay after delete', out.allVisible === 2],
          ['chips after delete',
            JSON.stringify(out.chipsAfterDelete) === JSON.stringify(['All', '+'])],
          ['folders saved locally', out.savedFolders === 0],
        ];
        out.checks = checks.map(x => x[0] + ': ' + (x[1] ? 'ok' : 'FAIL'));
        out.failedChecks = checks.filter(x => !x[1]).map(x => x[0]);
        return out;
      };
    `);
    dom.window.__runFoldersTest().then(out => {
      console.log(JSON.stringify(out, null, 1));
      process.exit(out.failedChecks && out.failedChecks.length ? 1 : 0);
    }).catch(e => {
      console.error('TEST FAILED:', e && e.stack || e);
      process.exit(1);
    });
  } catch (e) {
    console.error('INJECT FAILED:', e && e.stack || e);
    process.exit(1);
  }
}, 1500);
