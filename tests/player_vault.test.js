// vault.json: десктоп шифрует все токены мастер-паролем (PBKDF2 + AES-256-GCM),
// плеер расшифровывает через WebCrypto. Проверяем настоящий шифртекст из ss_vault.py:
// первый запуск спрашивает пароль один раз, неверный пароль не сохраняется,
// обновлённый vault подхватывается сам, «Forget password» забывает пароль.
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');
const { webcrypto } = require('crypto');
const { JSDOM } = require('jsdom');

const html = fs.readFileSync(path.join(__dirname, '..', 'docs', 'player.html'), 'utf8');
const ROOT = path.join(__dirname, '..');

function makeVault(keys, pass, iter) {
  const code = 'import sys, json, os\n'
    + 'sys.path.insert(0, os.environ["VAULT_ROOT"])\n'
    + 'import ss_vault\n'
    + 'keys = json.loads(os.environ["VAULT_KEYS"])\n'
    + 'data = ss_vault.build_vault_bytes(keys, os.environ["VAULT_PASS"], iterations=1000)\n'
    + 'sys.stdout.write(data.decode("utf-8"))\n';
  return execFileSync('python', ['-c', code], {
    encoding: 'utf8',
    env: {
      ...process.env,
      VAULT_ROOT: ROOT,
      VAULT_KEYS: JSON.stringify(keys),
      VAULT_PASS: pass,
    },
  });
}

const PASS = 'Test Pass 123';
const VAULT_V1 = makeVault({
  github: 'gh-TOKEN-xyz', github_repo: 'u/r', github_branch: 'main', github_dir: 'docs',
  deepseek: 'ds-KEY', groq: 'gsk-KEY', elevenlabs: 'el-KEY', updated: 111,
}, PASS);
const VAULT_V2 = makeVault({
  github: 'gh-TOKEN-2', github_repo: 'u/r', github_branch: 'main', github_dir: 'docs',
  deepseek: 'ds-KEY-2', groq: 'gsk-KEY-2', elevenlabs: 'el-KEY', updated: 222,
}, PASS);
const VAULT_V3 = makeVault({
  github: 'gh-TOKEN-3', github_repo: 'u/r', github_branch: 'main', github_dir: 'docs',
  deepseek: 'ds-KEY-3', groq: 'gsk-KEY-3', elevenlabs: 'el-KEY', updated: 333,
}, PASS);

const dom = new JSDOM(html, {
  runScripts: 'dangerously',
  url: 'http://127.0.0.1:8768/player.html',
  pretendToBeVisual: true,
  beforeParse(window) {
    window.__vaultText = VAULT_V1;
    try {
      Object.defineProperty(window, 'crypto', { value: webcrypto, configurable: true });
    } catch (e) {}
    const resp = (status, obj) => ({
      ok: status >= 200 && status < 300,
      status,
      json: async () => obj,
      text: async () => JSON.stringify(obj),
    });
    window.fetch = async url => {
      const u = String(url).split('?')[0];
      if (u.endsWith('/vault.json')) {
        if (!window.__vaultText) return resp(404, { message: 'Not Found' });
        return { ok: true, status: 200, json: async () => JSON.parse(window.__vaultText),
                 text: async () => window.__vaultText };
      }
      if (u.endsWith('/lessons.json')) return resp(200, { lessons: [] });
      if (u.endsWith('/marks.json')) return resp(200, { version: 1, lessons: {}, folders: [] });
      if (u.endsWith('/stats.json')) return resp(200, { version: 1, plays: {} });
      return resp(404, { message: 'Not Found' });
    };
    window.URL.createObjectURL = () => 'blob:test';
    window.URL.revokeObjectURL = () => {};
    const proto = window.HTMLMediaElement.prototype;
    proto.play = function () { return Promise.resolve(); };
    proto.pause = function () {};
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
window.__vaultDone = null;
window.__vaultError = null;
(async () => {
  const out = {};
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const $ = id => document.getElementById(id);

  // Старт: vault.json найден, ключей нет — плеер сам спросил мастер-пароль
  await wait(200);
  out.s1title = $('prompt-title').textContent;
  out.s1open = promptSheet.classList.contains('open');
  out.s1type = $('prompt-input').type;
  out.s1max = $('prompt-input').maxLength;
  out.s1group = !$('vault-group').hidden;

  // Неверный пароль: ключи не подставлены, пароль не запомнен, подсказка
  $('prompt-input').value = 'wrong pass';
  $('prompt-ok').click();
  await wait(500);
  out.s2token = gh.token === '';
  out.s2note = $('sheet-note').textContent;
  out.s2status = $('vault-status').textContent;
  out.s2pass = localStorage.getItem(VAULT_PASS_KEY) === null;
  out.s2closed = !promptSheet.classList.contains('open');

  // Кнопка Unlock → верный пароль: все ключи подставлены и запомнены
  $('vault-unlock').click();
  await wait(300);
  out.s3open = promptSheet.classList.contains('open');
  $('prompt-input').value = '  Test Pass 123  ';
  $('prompt-ok').click();
  await wait(600);
  out.s3token = gh.token;
  out.s3repo = gh.repo;
  out.s3branch = gh.branch;
  out.s3dir = gh.dir;
  out.s3ds = localStorage.getItem(DEEPSEEK_KEY_STORE);
  out.s3groq = localStorage.getItem(GROQ_KEY_STORE);
  out.s3pass = localStorage.getItem(VAULT_PASS_KEY);
  out.s3seen = !!localStorage.getItem(VAULT_SEEN_KEY);
  out.s3status = $('vault-status').textContent;
  out.s3note = $('sheet-note').textContent;
  out.s3closed = !promptSheet.classList.contains('open');
  // Ручного ввода токенов в настройках больше нет — только блок Cloud tokens
  out.s3noManual = !$('gh-token') && !$('gh-save') && !$('gh-check') && !$('gh-status')
    && !$('groq-key') && !$('deepseek-key') && !$('ai-keys-save') && !$('ai-keys-test')
    && !$('ai-keys-forget') && !$('ai-keys-status');

  // vault.json обновили на компьютере — подхватывается сам, без пароля
  __vaultText = ${JSON.stringify(VAULT_V2)};
  await refreshVault({});
  out.s4token = gh.token;
  out.s4ds = localStorage.getItem(DEEPSEEK_KEY_STORE);
  out.s4groq = localStorage.getItem(GROQ_KEY_STORE);
  out.s4prompt = promptSheet.classList.contains('open');
  out.s4seen = localStorage.getItem(VAULT_SEEN_KEY) !== out.s3seen;

  // Сохранённый пароль перестал подходить: он очищается, ключи не пропадают
  localStorage.setItem(VAULT_PASS_KEY, 'old-pass');
  setVaultSeen('');
  __vaultText = ${JSON.stringify(VAULT_V3)};
  await refreshVault({});
  out.s5pass = loadVaultPass() === '';
  out.s5token = gh.token;
  out.s5status = $('vault-status').textContent;
  // и по кнопке Unlock всё открывается новым вводом пароля
  $('vault-unlock').click();
  await wait(300);
  $('prompt-input').value = 'Test Pass 123';
  $('prompt-ok').click();
  await wait(600);
  out.s5unlocked = gh.token === 'gh-TOKEN-3' && localStorage.getItem(GROQ_KEY_STORE) === 'gsk-KEY-3';

  // Forget password: пароль и отпечаток забыты
  $('vault-forget').click();
  out.s6pass = localStorage.getItem(VAULT_PASS_KEY) === null;
  out.s6seen = localStorage.getItem(VAULT_SEEN_KEY) === null;
  out.s6status = $('vault-status').textContent;
  out.s6note = $('sheet-note').textContent;
  out.s6keep = gh.token === 'gh-TOKEN-3';

  // vault.json нет на сайте — блок Cloud tokens остаётся с подсказкой
  __vaultText = null;
  vaultInfo = null;
  await refreshVault({});
  out.s7group = !$('vault-group').hidden;
  out.s7hint = $('vault-status').textContent;

  window.__vaultDone = out;
})().catch(e => { window.__vaultError = String(e && e.stack || e); });
`;

setTimeout(() => {
  try {
    runInPage(PAGE);
    const t0 = Date.now();
    const timer = setInterval(() => {
      const w = dom.window;
      if (w.__vaultError) {
        clearInterval(timer);
        console.error('ERROR:', w.__vaultError);
        process.exit(1);
      }
      if (!w.__vaultDone) {
        if (Date.now() - t0 > 20000) {
          clearInterval(timer);
          console.error('TIMEOUT');
          process.exit(1);
        }
        return;
      }
      clearInterval(timer);
      const r = w.__vaultDone;
      const checks = [
        ['startup asks master password once', r.s1title === 'Master password (vault.json)' && r.s1open === true],
        ['prompt input is a long password field', r.s1type === 'password' && r.s1max === 128],
        ['vault section is visible', r.s1group === true],
        ['wrong password: token not set', r.s2token === true],
        ['wrong password: note shown', r.s2note.indexOf('Wrong master password') >= 0],
        ['wrong password: status hint', r.s2status.indexOf('Wrong master password') >= 0],
        ['wrong password: not remembered', r.s2pass === true],
        ['wrong password: prompt closed', r.s2closed === true],
        ['unlock button opens prompt', r.s3open === true],
        ['github token applied from vault', r.s3token === 'gh-TOKEN-xyz'],
        ['github repo/branch/dir applied', r.s3repo === 'u/r' && r.s3branch === 'main' && r.s3dir === 'docs'],
        ['deepseek key applied', r.s3ds === 'ds-KEY'],
        ['groq key applied', r.s3groq === 'gsk-KEY'],
        ['master pass remembered (trimmed)', r.s3pass === 'Test Pass 123'],
        ['vault fingerprint saved', r.s3seen === true],
        ['vault status unlocked', r.s3status === 'Tokens (GitHub, DeepSeek, Groq) are taken from vault.json'],
        ['no manual token inputs in settings', r.s3noManual === true],
        ['unlock note shown', r.s3note === 'Tokens unlocked from vault'],
        ['prompt closed after unlock', r.s3closed === true],
        ['updated vault applies without prompt', r.s4token === 'gh-TOKEN-2'],
        ['updated keys applied', r.s4ds === 'ds-KEY-2' && r.s4groq === 'gsk-KEY-2'],
        ['no prompt for updated vault', r.s4prompt === false],
        ['seen fingerprint updated', r.s4seen === true],
        ['stale saved pass cleared', r.s5pass === true],
        ['keys kept when pass stale', r.s5token === 'gh-TOKEN-2'],
        ['locked status hint shown', r.s5status === 'Enter the master password once — all tokens fill in automatically'],
        ['manual unlock works after stale pass', r.s5unlocked === true],
        ['forget clears pass', r.s6pass === true && r.s6seen === true],
        ['forget status/note', r.s6status === 'Master password forgotten on this device' && r.s6note === 'Master password forgotten on this device'],
        ['forget keeps current keys', r.s6keep === true],
        ['missing vault keeps section with hint',
          r.s7group === true && r.s7hint === 'vault.json not found — create it on your computer (Tokens → Save)'],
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
