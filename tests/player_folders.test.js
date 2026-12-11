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
            data:{ phrases:[], marks:[], length_label:'medium' }, file:'Alpha.lesson' },
          { key:'B', title:'Beta', favorite:false, trashed:false, added:1, folder:'',
            data:{ phrases:[{en:'x'},{en:'y'},{en:'z'}], marks:[], duration:62 },
            file:'Beta.lesson' },
        ];
        folders = [];
        folderFilter = '';
        refreshLessons();
        out.chipsEmpty = Array.from(document.querySelectorAll('#folders .folder-chip')).map(x => x.textContent);
        out.metaLabel = document.querySelector('#lessons .lesson .lesson-meta').textContent;
        out.metaFallback = document.querySelectorAll('#lessons .lesson .lesson-meta')[1].textContent;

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

        // Цвет папки: пункт «Color» → палитра → Teal
        openFolderMenu(fid);
        await wait(20);
        const colorItem = Array.from(document.querySelectorAll('#menu-list .menu-item'))
          .find(b => b.textContent === 'Color');
        colorItem.click();
        await wait(20);
        out.colorTitle = document.getElementById('menu-title').textContent;
        out.colorCount = document.querySelectorAll('#menu-list .menu-item').length;
        Array.from(document.querySelectorAll('#menu-list .menu-item'))
          .find(b => b.textContent === 'Teal').click();
        await wait(30);
        out.folderColor = folders[0].color;
        const travelChip = Array.from(document.querySelectorAll('#folders .folder-chip'))
          .find(x => x.textContent === 'Travel');
        out.chipColor = travelChip ? travelChip.style.color : '';
        out.chipBorder = travelChip ? travelChip.style.borderColor : '';
        out.savedColor = (JSON.parse(localStorage.getItem('ss-player:folders') || '[]')[0] || {}).color;

        // Свайп влево по уроку из папки → All
        folderFilter = '';
        refreshLessons();
        const betaRow = Array.from(document.querySelectorAll('#lessons .lesson'))
          .find(r => r.textContent.indexOf('Beta') >= 0);
        out.rootAction = !!betaRow.querySelector('.lesson-action.root');
        // Оформление действий: оранжевый All, без цветных полос, без выделения
        const css = document.querySelector('style').textContent;
        const cssRule = sel => {
          const i = css.indexOf(sel);
          return i < 0 ? '' : css.slice(i, css.indexOf('}', i) + 1);
        };
        out.actionAccent = cssRule('.lesson-action.root').indexOf('var(--accent)') >= 0;
        out.noStripeBg = ['.lesson-action.trash', '.lesson-action.restore', '.lesson-action.root']
          .every(s => cssRule(s).indexOf('background: #') < 0
            && cssRule(s).indexOf('background:#') < 0);
        out.noSelect = cssRule('html, body').indexOf('user-select: none') >= 0
          && cssRule('html, body').indexOf('touch-callout: none') >= 0;
        const betaInner = betaRow.querySelector('.lesson-inner');
        const ptr = (type, x) => {
          const e = new window.Event(type, { bubbles: true });
          e.clientX = x; e.clientY = 100;
          betaInner.dispatchEvent(e);
        };
        ptr('pointerdown', 220);
        ptr('pointermove', 90);
        ptr('pointerup', 90);
        await wait(260);
        out.swipeFolder = lessons.find(x => x.key === 'B').folder;

        // Предпросмотр текста: быстро глянуть фразы перед решением
        openPreviewSheet('B');
        await wait(30);
        out.previewTitle = document.getElementById('preview-title').textContent;
        out.previewMeta = document.getElementById('preview-meta').textContent;
        out.previewLines = document.querySelectorAll('#preview-list .preview-line').length;
        out.previewFirst = document.querySelector('#preview-list .preview-line').textContent;
        out.previewOpen = document.getElementById('preview-open').textContent;
        out.previewDelete = document.getElementById('preview-delete').textContent;
        out.previewShown = document.getElementById('preview-sheet').classList.contains('shown');
        closePreview();
        await wait(20);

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
          ['meta shows length label', out.metaLabel === 'MEDIUM'],
          ['meta falls back to time and phrases', out.metaFallback === '1:02 · 3'],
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
          ['menu offers text preview', out.menuItems[0] === 'Preview text'],
          ['move menu lists folders',
            out.moveItems.indexOf('New folder…') >= 0
            && out.moveItems.some(x => x.indexOf('Basics') === 0)],
          ['current folder checked', out.moveChecked === true],
          ['no folder clears assignment', out.aUnfiled === true],
          ['folder menu offers rename, color and delete',
            out.folderMenu.join('|') === 'Rename folder|Color|Delete folder'],
          ['folder renamed', out.renamed === 'Travel'],
          ['color picker opens', out.colorTitle === 'Folder color' && out.colorCount === 6],
          ['folder color saved', out.folderColor === '#4ecdc4'],
          ['chip uses folder color', /4ecdc4|78, 205, 196/i.test(out.chipColor || '')],
          ['chip border uses folder color', /4ecdc4|78, 205, 196/i.test(out.chipBorder || '')],
          ['color persisted locally', out.savedColor === '#4ecdc4'],
          ['filed lesson shows All action', out.rootAction === true],
          ['swipe All action is accent orange', out.actionAccent === true],
          ['swipe actions have no colored stripe', out.noStripeBg === true],
          ['UI text cannot be selected', out.noSelect === true],
          ['swipe left moves lesson to All', out.swipeFolder === ''],
          ['preview opens with lesson title and phrases',
            out.previewTitle === 'Beta' && out.previewLines === 3
            && out.previewFirst.indexOf('x') >= 0],
          ['preview meta shows time and phrase count',
            out.previewMeta === '1:02 · 3 phrases'],
          ['preview offers open and delete actions',
            out.previewOpen === 'Open lesson' && out.previewDelete === 'Move to bin'
            && out.previewShown === true],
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
