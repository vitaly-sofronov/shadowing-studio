// Синхронизация между устройствами: папки (слияние + удаления), закладки
// (диффы), избранное, папка урока, summary, статистика. Проверяем на
// поддельном GitHub API с настоящими sha-конфликтами (409) и сбоями.
const fs = require('fs');
const path = require('path');
const { JSDOM } = require('jsdom');

const html = fs.readFileSync(path.join(__dirname, '..', 'docs', 'player.html'), 'utf8');

const dom = new JSDOM(html, {
  runScripts: 'dangerously',
  url: 'http://127.0.0.1:8768/player.html',
  pretendToBeVisual: true,
  beforeParse(window) {
    const enc = s => Buffer.from(String(s), 'utf8').toString('base64');
    const dec = b => Buffer.from(String(b), 'base64').toString('utf8');
    const gh = { files: {}, shaSeq: 0, failPuts: 0, conflictOnce: null };
    window.__gh = gh;
    window.__setRepoFile = (name, obj) => {
      gh.shaSeq += 1;
      gh.files[name] = { text: JSON.stringify(obj), sha: 's' + gh.shaSeq };
    };
    window.__getRepoFile = name => {
      const f = gh.files[name];
      return f ? JSON.parse(f.text) : null;
    };
    window.__setRepoFile('docs/lessons.json', { lessons: [] });
    window.__setRepoFile('docs/marks.json', { version: 1, lessons: {}, folders: [] });
    const resp = (status, obj) => ({
      ok: status >= 200 && status < 300,
      status,
      json: async () => obj,
      text: async () => JSON.stringify(obj),
    });
    window.fetch = async (url, opts) => {
      const u = String(url);
      const method = (opts && opts.method) || 'GET';
      if (u.startsWith('https://api.github.com')) {
        const m = u.match(/\/repos\/[^/]+\/[^/]+\/contents\/(.+?)(\?|$)/);
        if (m && method === 'GET') {
          const name = decodeURIComponent(m[1]);
          const f = gh.files[name];
          if (!f) return resp(404, { message: 'Not Found' });
          return resp(200, { sha: f.sha, content: enc(f.text) });
        }
        if (m && method === 'PUT') {
          const name = decodeURIComponent(m[1]);
          let body = {};
          try { body = JSON.parse(opts.body || '{}'); } catch (e) {}
          if (gh.failPuts > 0) {
            gh.failPuts -= 1;
            return resp(500, { message: 'boom' });
          }
          if (gh.conflictOnce) {
            const hook = gh.conflictOnce;
            gh.conflictOnce = null;
            hook(name);
          }
          const cur = gh.files[name];
          if (cur && body.sha !== cur.sha) {
            return resp(409, { message: name + ' is at ' + cur.sha + ' but expected ' + body.sha });
          }
          if (!cur && body.sha) return resp(409, { message: 'sha given for missing file' });
          gh.shaSeq += 1;
          gh.files[name] = { text: dec(body.content), sha: 's' + gh.shaSeq };
          return resp(200, { content: { sha: 's' + gh.shaSeq } });
        }
        return resp(404, { message: 'Not Found' });
      }
      // сайт (GitHub Pages): lessons.json / marks.json / stats.json
      const rel = u.split('?')[0].split('/').pop();
      const f = gh.files['docs/' + decodeURIComponent(rel)];
      if (f) {
        return { ok: true, status: 200, json: async () => JSON.parse(f.text), text: async () => f.text };
      }
      return resp(404, { message: 'Not Found' });
    };
    window.URL.createObjectURL = () => 'blob:test';
    window.URL.revokeObjectURL = () => {};
    const proto = window.HTMLMediaElement.prototype;
    proto.play = function () { this._paused = false; return Promise.resolve(); };
    proto.pause = function () { this._paused = true; };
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

const PAGE = `
window.__syncDone = null;
window.__syncError = null;
(async () => {
  const out = {};
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const mkLesson = (key, title, n) => ({
    key, title, file: key + '.lesson', stamp: 's1', favorite: false, folder: '',
    trashed: false, added: 1, summary: '',
    data: {
      phrases: Array.from({ length: n }, (_, i) => ({ en: key + i, t0: i * 2, t1: i * 2 + 1 })),
      marks: new Array(n).fill(false), folder: '', summary: ''
    }
  });
  let DB = [mkLesson('A', 'Alpha', 3), mkLesson('B', 'Beta', 2)];
  dbAll = async () => DB.map(x => JSON.parse(JSON.stringify(x)));
  dbPatch = async (key, patch) => {
    const it = DB.find(x => x.key === key);
    if (!it) return;
    Object.assign(it, patch);
    if (it.data) {
      Object.assign(it.data, patch);
    }
  };
  await loadLessons();
  const resetLocal = () => {
    localStorage.removeItem(FOLDERS_KEY);
    localStorage.removeItem(FOLDERS_DELETED_KEY);
    localStorage.removeItem(OUTBOX_KEY);
    folders = []; foldersDeleted = {}; folderFilter = '';
    outbox = { lessons: {}, summary: {} };
    gh.token = 'tok'; gh.repo = 'u/r'; gh.branch = 'main'; gh.dir = 'docs';
    __gh.failPuts = 0; __gh.conflictOnce = null;
  };
  const resetRepo = (marks, lessonsJson, stats) => {
    __setRepoFile('docs/marks.json', marks || { version: 1, lessons: {}, folders: [] });
    __setRepoFile('docs/lessons.json', lessonsJson || { lessons: [] });
    __setRepoFile('docs/stats.json', stats || { version: 1, plays: {} });
  };
  const freshDB = () => {
    DB = [mkLesson('A', 'Alpha', 3), mkLesson('B', 'Beta', 2)];
    return loadLessons().then(() => wait(0));
  };

  // 1. Папки двух устройств складываются, а не затирают друг друга
  await freshDB(); resetLocal();
  resetRepo({ version: 1, lessons: {},
    folders: [{ id: 'fA', name: 'Work', color: '#f08a3c', at: 900 }] });
  folders = [{ id: 'fB', name: 'Travel', color: '', at: 1000 }];
  const ok1 = await pushFolders();
  const rm1 = __getRepoFile('docs/marks.json');
  out.s1ok = ok1;
  out.s1local = folders.map(f => f.id).sort().join(',');
  out.s1remote = rm1.folders.map(f => f.id).sort().join(',');
  out.s1color = rm1.folders.find(f => f.id === 'fA').color === '#f08a3c';

  // 2. Удаление папки: надгробие в облаке, уроки освобождены локально и в облаке
  await freshDB(); resetLocal();
  resetRepo({ version: 1,
    lessons: { A: { favorite: false, folder: 'fA', marks: [false, false, false], n: 3 } },
    folders: [{ id: 'fA', name: 'Work', color: '', at: 900 },
              { id: 'fB', name: 'Travel', color: '', at: 1000 }] });
  folders = [{ id: 'fA', name: 'Work', color: '', at: 900 },
             { id: 'fB', name: 'Travel', color: '', at: 1000 }];
  DB[0].folder = 'fA'; DB[0].data.folder = 'fA';
  await loadLessons();
  deleteFolder('fA');
  await wait(120);
  const rm2 = __getRepoFile('docs/marks.json');
  out.s2local = folders.map(f => f.id).join(',');
  out.s2tomb = !!foldersDeleted.fA;
  out.s2remoteFolders = rm2.folders.map(f => f.id).join(',');
  out.s2remoteTomb = !!(rm2.folders_deleted && rm2.folders_deleted.fA);
  out.s2lessonLocal = DB[0].folder;
  out.s2lessonRemote = rm2.lessons.A.folder;

  // 2b. Устройство со старым списком не воскрешает папку и не теряет удаление
  DB[0].folder = 'fA'; DB[0].data.folder = 'fA';
  await loadLessons();
  folders = [{ id: 'fA', name: 'Work', color: '', at: 900 },
             { id: 'fB', name: 'Travel', color: '', at: 1000 }];
  foldersDeleted = {};
  const ch2 = await syncMarksFromFile();
  const rm2b = __getRepoFile('docs/marks.json');
  out.s2bFolders = folders.map(f => f.id).join(',');
  out.s2bRemote = rm2b.folders.map(f => f.id).join(',');
  out.s2bTomb = !!foldersDeleted.fA;
  out.s2bLesson = DB[0].folder;

  // 3. Закладки: свой дифф накладывается на чужие закладки, чужие сохраняются
  await freshDB(); resetLocal();
  resetRepo({ version: 1,
    lessons: { A: { marks: [false, false, true], n: 3 } }, folders: [] });
  queueLessonPatch('A', { marks: { 1: true }, n: 3 });
  out.s3persist = localStorage.getItem(OUTBOX_KEY).indexOf('"1":true') >= 0;
  const ok3 = await flushOutbox();
  const rm3 = __getRepoFile('docs/marks.json');
  out.s3ok = ok3;
  out.s3marks = rm3.lessons.A.marks.join(',');
  out.s3n = rm3.lessons.A.n;
  out.s3outbox = !!outbox.lessons.A;

  // 4. Конфликт (409): перечитываем, сливаем обе правки, повторяем
  await freshDB(); resetLocal();
  resetRepo({ version: 1,
    lessons: { A: { marks: [false, false, true], n: 3 } }, folders: [] });
  queueLessonPatch('A', { marks: { 1: true }, n: 3 });
  __gh.conflictOnce = () => {
    const f = __getRepoFile('docs/marks.json');
    f.lessons.A.marks = [true, false, true];
    __setRepoFile('docs/marks.json', f);
  };
  const ok4 = await flushOutbox();
  const rm4 = __getRepoFile('docs/marks.json');
  out.s4marks = rm4.lessons.A.marks.join(',');
  out.s4ok = ok4 && !outbox.lessons.A;

  // 4b. Сбой сети: правка переживает перезагрузку и уходит при повторе
  await freshDB(); resetLocal();
  resetRepo();
  __gh.failPuts = 3;
  queueLessonPatch('A', { favorite: true });
  const ok5 = await flushOutbox();
  out.s5failed = ok5 === false && !!outbox.lessons.A && outbox.lessons.A.favorite === true;
  const saved5 = JSON.parse(localStorage.getItem(OUTBOX_KEY) || '{}');
  out.s5persist = !!(saved5.lessons && saved5.lessons.A && saved5.lessons.A.favorite === true);
  const ok5b = await flushOutbox();
  const rm5 = __getRepoFile('docs/marks.json');
  out.s5retry = ok5b && rm5.lessons.A.favorite === true && !outbox.lessons.A;

  // 5. Синхронизация не перетирает очередь; неизвестную папку не стирает
  await freshDB(); resetLocal();
  resetRepo({ version: 1,
    lessons: {
      A: { favorite: true, folder: 'fNew', marks: [true, false, false], n: 3 },
      B: { folder: 'fUnknown' }
    },
    folders: [{ id: 'fNew', name: 'New', color: '', at: 5 }] });
  DB[1].folder = 'fKeep'; DB[1].data.folder = 'fKeep';
  await loadLessons();
  queueLessonPatch('A', { favorite: false });
  __gh.failPuts = 3;   // отправка не удалась (офлайн)
  await syncMarksFromFile();
  out.s5fav = DB[0].favorite;
  out.s5folder = DB[0].folder;
  out.s5marks = DB[0].data.marks.join(',');
  out.s5unknown = DB[1].folder;
  out.s5folders = folders.map(f => f.id).join(',');
  out.s5pending = !!(outbox.lessons.A && outbox.lessons.A.favorite === false);
  __gh.failPuts = 0;
  const ok5c = await flushOutbox();
  const rm5b = __getRepoFile('docs/marks.json');
  out.s5pushed = ok5c && rm5b.lessons.A.favorite === false && !outbox.lessons.A;
  out.s5keepFolder = rm5b.lessons.A.folder === 'fNew';

  // 6. Summary: запись, очередь при сбое, повтор при конфликте
  await freshDB(); resetLocal();
  resetRepo({ version: 1, lessons: {}, folders: [] }, {
    lessons: [
      { key: 'A', title: 'Alpha', file: 'A.lesson', stamp: 's1', summary: 'Old A' },
      { key: 'B', title: 'Beta', file: 'B.lesson', stamp: 's1' }
    ]
  });
  const ok6 = await pushLessonSummary('B', 'Brand new summary');
  let lm6 = __getRepoFile('docs/lessons.json');
  out.s6ok = ok6;
  out.s6summary = (lm6.lessons.find(x => x.key === 'B') || {}).summary;
  out.s6cleared = !outbox.summary.B;
  __gh.failPuts = 3;
  const ok6b = await pushLessonSummary('A', 'Fresh A');
  out.s6fail = ok6b === false && outbox.summary.A === 'Fresh A';
  lm6 = __getRepoFile('docs/lessons.json');
  out.s6kept = lm6.lessons.find(x => x.key === 'A').summary === 'Old A';
  __gh.failPuts = 0;
  __gh.conflictOnce = () => {
    const f = __getRepoFile('docs/lessons.json');
    f.lessons.find(x => x.key === 'B').quiz = true;
    __setRepoFile('docs/lessons.json', f);
  };
  const ok6c = await flushPendingSummaries();
  lm6 = __getRepoFile('docs/lessons.json');
  out.s6flushed = ok6c && lm6.lessons.find(x => x.key === 'A').summary === 'Fresh A';
  out.s6conflict = lm6.lessons.find(x => x.key === 'B').quiz === true;
  out.s6clearedA = !outbox.summary.A;

  // 7. Статистика: свежее чтение через API, слияние и повтор при конфликте
  await freshDB(); resetLocal();
  resetRepo({ version: 1, lessons: {}, folders: [] }, { lessons: [] },
             { version: 1, plays: { A: 5 } });
  plays = { A: 5, B: 2 };
  playsPending = { B: 2 };
  savePlays();
  __gh.conflictOnce = () => {
    const s = __getRepoFile('docs/stats.json');
    s.plays.C = 4;
    __setRepoFile('docs/stats.json', s);
  };
  const ok7 = await pushStats();
  const st7 = __getRepoFile('docs/stats.json');
  out.s7ok = ok7;
  out.s7A = st7.plays.A;
  out.s7B = st7.plays.B;
  out.s7C = st7.plays.C;
  out.s7pend = Object.keys(playsPending).length === 0;
  out.s7localC = plays.C;

  // 8. Без токена правка в очереди; токен появился — синхронизация её шлёт
  await freshDB(); resetLocal();
  resetRepo();
  gh.token = '';
  await pushFavorite('A', true);
  out.s8queued = !!(outbox.lessons.A && outbox.lessons.A.favorite === true);
  gh.token = 'tok';
  await syncMarksFromFile();
  const rm8 = __getRepoFile('docs/marks.json');
  out.s8remote = !!(rm8.lessons.A && rm8.lessons.A.favorite === true);
  out.s8cleared = !outbox.lessons.A;

  // 9. Перенос урока в папку: уходит в облако (и не теряется без токена)
  await freshDB(); resetLocal();
  resetRepo();
  gh.token = '';
  folders = [{ id: 'fX', name: 'Work', color: '', at: 10 }];
  await setLessonFolder('A', 'fX');
  out.s9queued = !!(outbox.lessons.A && outbox.lessons.A.folder === 'fX');
  gh.token = 'tok';
  await syncMarksFromFile();
  const rm9 = __getRepoFile('docs/marks.json');
  out.s9remote = !!(rm9.lessons.A && rm9.lessons.A.folder === 'fX');
  out.s9local = DB[0].folder === 'fX';
  out.s9folders = (rm9.folders || []).some(f => f.id === 'fX');

  window.__syncDone = out;
})().catch(e => { window.__syncError = String(e && e.stack || e); });
`;

setTimeout(() => {
  try {
    runInPage(PAGE);
    const t0 = Date.now();
    const timer = setInterval(() => {
      const w = dom.window;
      if (w.__syncError) {
        clearInterval(timer);
        console.error('ERROR:', w.__syncError);
        process.exit(1);
      }
      if (!w.__syncDone) {
        if (Date.now() - t0 > 20000) {
          clearInterval(timer);
          console.error('TIMEOUT');
          process.exit(1);
        }
        return;
      }
      clearInterval(timer);
      const r = w.__syncDone;
      const checks = [
        ['folders merge: push ok', r.s1ok === true],
        ['folders merge: both folders kept locally', r.s1local === 'fA,fB'],
        ['folders merge: both folders kept remotely', r.s1remote === 'fA,fB'],
        ['folders merge: remote folder color preserved', r.s1color === true],
        ['delete folder: removed locally', r.s2local === 'fB'],
        ['delete folder: tombstone kept locally', r.s2tomb === true],
        ['delete folder: removed in cloud', r.s2remoteFolders === 'fB'],
        ['delete folder: tombstone pushed', r.s2remoteTomb === true],
        ['delete folder: lesson unfiled locally', r.s2lessonLocal === ''],
        ['delete folder: lesson unfiled in cloud', r.s2lessonRemote === ''],
        ['stale device: folder not resurrected', r.s2bFolders === 'fB' && r.s2bRemote === 'fB'],
        ['stale device: tombstone synced', r.s2bTomb === true],
        ['stale device: lesson freed by tombstone', r.s2bLesson === ''],
        ['marks diff: queued in localStorage', r.s3persist === true],
        ['marks diff: pushed ok', r.s3ok === true],
        ['marks diff: merged with foreign marks', r.s3marks === 'false,true,true'],
        ['marks diff: phrase count kept', r.s3n === 3],
        ['marks diff: outbox cleared', r.s3outbox === false],
        ['conflict: merged both sides on retry', r.s4marks === 'true,true,true'],
        ['conflict: outbox cleared after retry', r.s4ok === true],
        ['offline: outbox keeps pending favorite', r.s5failed === true],
        ['offline: pending persisted', r.s5persist === true],
        ['offline: retry pushes pending', r.s5retry === true],
        ['sync: pending favorite not overwritten', r.s5fav === false],
        ['sync: remote folder applied', r.s5folder === 'fNew'],
        ['sync: remote marks applied', r.s5marks === 'true,false,false'],
        ['sync: unknown folder not cleared', r.s5unknown === 'fKeep'],
        ['sync: remote folder list applied', r.s5folders === 'fNew'],
        ['sync: pending still queued', r.s5pending === true],
        ['sync: pending pushed later', r.s5pushed === true && r.s5keepFolder === true],
        ['summary: saved to manifest', r.s6ok === true && r.s6summary === 'Brand new summary'],
        ['summary: cleared from queue', r.s6cleared === true],
        ['summary: failure keeps queue', r.s6fail === true],
        ['summary: failure keeps remote old', r.s6kept === true],
        ['summary: pending flushed later', r.s6flushed === true && r.s6clearedA === true],
        ['summary: conflict retry keeps other changes', r.s6conflict === true],
        ['stats: push ok', r.s7ok === true],
        ['stats: remote counts merged', r.s7A === 5 && r.s7B === 2 && r.s7C === 4],
        ['stats: queue cleared', r.s7pend === true],
        ['stats: local counts updated', r.s7localC === 4],
        ['tokenless: favorite queued', r.s8queued === true],
        ['tokenless: pushed after token added', r.s8remote === true && r.s8cleared === true],
        ['tokenless: folder move queued', r.s9queued === true],
        ['tokenless: folder move synced', r.s9remote === true && r.s9folders === true],
        ['tokenless: folder move kept locally', r.s9local === true],
      ];
      const failed = checks.filter(x => !x[1]);
      console.log(JSON.stringify({ checks: checks.map(x => x[0] + ': ' + (x[1] ? 'ok' : 'FAIL')), result: r }, null, 1));
      process.exit(failed.length ? 1 : 0);
    }, 50);
  } catch (e) {
    console.error(e);
    process.exit(1);
  }
}, 600);
