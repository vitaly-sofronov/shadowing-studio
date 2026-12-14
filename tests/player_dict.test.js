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
      window.__runDictTest = async function () {
        const out = {};
        const wait = ms => new Promise(r => setTimeout(r, ms));
        localStorage.removeItem('ss-player:dict:cache');
        localStorage.removeItem('ss-player:dict:saved');
        localStorage.removeItem('ss-player:dict:recent');

        // Подменяем ИИ: проверяем карточку, кэш и интерфейс, без сети
        let baseCalls = 0;
        const realAsk = dictAsk;
        dictAsk = async function (system, user) {
          const s = String(system || '');
          if (s.indexOf("learner's dictionary") >= 0) {
            baseCalls++;
            const word = (String(user).match(/Fragment: "([^"]*)"/) || [])[1] || '';
            const sentence = (String(user).match(/Sentence: "([^"]*)"/) || [])[1] || '';
            if (word === 'This is a sentence.') {
              return { text: word, type: 'sentence', definition: 'A complete idea with a subject and a verb.',
                       in_context: '', synonyms: [], antonyms: [], collocations: [], examples: [] };
            }
            if (word === 'quickly') {
              return { text: word, type: 'collocation', fixed_expression: false,
                       definition: 'At a fast speed.', in_context: 'Here it describes the solving.',
                       synonyms: ['fast'], antonyms: ['slowly'], collocations: [], examples: [] };
            }
            return {
              text: word, type: 'word', ipa: 'rɪˈzɒlv', pos: 'verb', register: 'neutral',
              level: 'B1', frequency: 'common',
              definition: 'To solve a problem or end a difficulty.',
              in_context: sentence ? 'Here it means to solve the issue.' : '',
              synonyms: word === 'settle' ? ['fix', 'solve'] : ['settle', 'solve', 'fix'],
              antonyms: ['create'],
              collocations: ['resolve an issue', 'resolve a conflict'],
              examples: ['We resolved the problem.', 'She resolved to try again.'],
            };
          }
          if (s.indexOf('translate English') >= 0) {
            return { translations: [
              { text: 'решить', nuance: 'neutral' },
              { text: 'уладить', nuance: 'figurative' },
            ] };
          }
          if (s.indexOf('origin of English') >= 0) {
            return { is_fixed_expression: true, summary: 'From Latin resolvere.',
                     detail: 'It came into English through Old French.', certainty: 'confident' };
          }
          if (s.indexOf('cognitive-semantic') >= 0) {
            return { is_expression: true, core: 'To make a problem go away.',
                     image: 'A tight knot becoming loose.',
                     structure: 'Someone faces a problem and ends it.',
                     etymology: 'From Latin resolvere.',
                     pragmatic: 'Used for problems and decisions.',
                     boundaries: 'More formal than fix.',
                     usage: 'They resolved the conflict peacefully.' };
          }
          return {};
        };

        // Плашка «Explain» после выделения: подменяет ряд кнопок и обновляется на лету
        const realSel = window.getSelection;
        const realHas = phraseHasSelection;
        let fakeSel = 'resolved';
        phraseEl.textContent = 'We resolved it quickly.';
        window.getSelection = () => ({
          isCollapsed: false, rangeCount: 1,
          toString: () => fakeSel,
          getRangeAt: () => ({ commonAncestorContainer: phraseEl }),
          removeAllRanges() {}, addRange() {},
        });
        phraseHasSelection = () => true;
        showSelectionChip();
        out.chipShown = document.getElementById('sel-chip').classList.contains('shown');
        out.chipText = document.getElementById('sel-chip-text').textContent;
        out.chipReplacesControls = document.body.classList.contains('selecting-text');
        fakeSel = 'resolved the issue';
        updateSelectionChip();
        out.chipLive = document.getElementById('sel-chip-text').textContent.indexOf('resolved the issue') >= 0;
        fakeSel = 'resolved the issue quickly and moved on to the next task without any delay';
        updateSelectionChip();
        out.chipFull = document.getElementById('sel-chip-text').textContent.indexOf(fakeSel) >= 0;
        hideSelectionChip();
        out.chipHidden = !document.getElementById('sel-chip').classList.contains('shown');
        out.controlsBack = !document.body.classList.contains('selecting-text');
        window.getSelection = realSel;
        phraseHasSelection = realHas;

        // Базовая карточка
        dictOpen('resolve', 'We resolved the issue quickly.');
        await wait(40);
        out.sheetShown = document.getElementById('explain-sheet').classList.contains('shown');
        out.word = document.getElementById('explain-word').textContent;
        out.definition = (document.querySelector('#explain-base .dict-def') || {}).textContent || '';
        out.context = (document.querySelector('#explain-base .dict-context') || {}).textContent || '';
        out.quote = (document.querySelector('#explain-base .dict-quote') || {}).textContent || '';
        out.chipCount = document.querySelectorAll('#explain-base .dict-chip').length;
        out.tags = Array.from(document.querySelectorAll('#explain-chips .tag')).map(x => x.textContent).join(',');
        out.originVisible = !document.getElementById('explain-origin').hidden;
        out.rusEnabled = !document.getElementById('explain-rus').disabled;
        out.recentCount = JSON.parse(localStorage.getItem('ss-player:dict:recent') || '[]').length;

        // Синоним открывается как отдельная карточка, «назад» возвращает
        document.querySelector('#explain-base .dict-chip').click();
        await wait(40);
        out.synWord = document.getElementById('explain-word').textContent;
        out.backShown = !document.getElementById('explain-back').hidden;
        document.getElementById('explain-back').click();
        await wait(40);
        out.backWord = document.getElementById('explain-word').textContent;
        out.backHidden = document.getElementById('explain-back').hidden;

        // Rus
        document.getElementById('explain-rus').click();
        await wait(40);
        out.rusText = document.getElementById('explain-sections').textContent;
        out.rusOn = document.getElementById('explain-rus').classList.contains('on');

        // Origin
        document.getElementById('explain-origin').click();
        await wait(40);
        out.originText = document.getElementById('explain-sections').textContent;

        // Meaning map: все семь блоков
        document.getElementById('explain-map').click();
        await wait(40);
        const sections = document.getElementById('explain-sections').textContent;
        out.mapBlocks = ['Core meaning', 'Mental image', 'Conceptual structure', 'Etymology',
          'Pragmatic meaning', 'Semantic boundaries', 'Real-life usage']
          .filter(x => sections.indexOf(x) >= 0).length;

        // Save word
        document.getElementById('explain-save').click();
        await wait(10);
        out.savedCount = JSON.parse(localStorage.getItem('ss-player:dict:saved') || '[]').length;
        out.saveStar = document.getElementById('explain-save').textContent;

        // Look up: история и мой словарь
        closeExplain();
        await wait(280);
        openLookup();
        await wait(30);
        out.lookupShown = document.getElementById('lookup-sheet').classList.contains('shown');
        out.recentItems = document.querySelectorAll('#lookup-list .lookup-item-row').length;
        document.getElementById('lookup-saved').click();
        await wait(10);
        out.savedItems = document.querySelectorAll('#lookup-list .lookup-item-row').length;
        const savedBtn = document.querySelector('#lookup-list .lookup-item');
        if (savedBtn) savedBtn.click();
        await wait(40);
        out.savedOpen = document.getElementById('explain-word').textContent;
        out.savedPreloaded = (document.querySelector('#explain-base .dict-def') || {}).textContent || '';
        closeExplain();
        await wait(280);

        // Ручной ввод своей фразы
        openLookup();
        await wait(20);
        document.getElementById('lookup-input').value = 'take off';
        document.getElementById('lookup-go').click();
        await wait(60);
        out.manualWord = document.getElementById('explain-word').textContent;

        // Свободное предложение: Origin и Meaning map не показываются
        dictOpen('This is a sentence.', '');
        await wait(40);
        out.sentenceOriginHidden = document.getElementById('explain-origin').hidden;
        out.sentenceMapHidden = document.getElementById('explain-map').hidden;
        out.sentenceNote = !!document.querySelector('#explain-base .dict-note');

        // Свободная фраза: кнопки остаются, но неактивны и приглушены
        dictOpen('quickly', '');
        await wait(40);
        out.freeOriginDisabled = document.getElementById('explain-origin').disabled;
        out.freeMapDisabled = document.getElementById('explain-map').disabled;
        out.freeButtonsVisible = !document.getElementById('explain-origin').hidden
          && !document.getElementById('explain-map').hidden;

        // Кэш: повторный запрос не идёт в ИИ
        const before = baseCalls;
        dictOpen('resolve', 'We resolved the issue quickly.');
        await wait(40);
        out.cacheHit = baseCalls === before;

        // Без ключа — понятная ошибка
        dictAsk = realAsk;
        const savedAi = aiKeys;
        aiKeys = () => ({ groq: '', deepseek: '' });
        let noKey = '';
        try { await dictAsk('system', 'user'); } catch (e) { noKey = e.code || ''; }
        out.noKey = noKey;
        aiKeys = savedAi;

        const checks = [
          ['selection chip shows the fragment',
            out.chipShown === true && out.chipText.indexOf('resolved') >= 0],
          ['selection chip replaces the control row', out.chipReplacesControls === true],
          ['selection chip updates while the selection grows', out.chipLive === true],
          ['selection chip shows the whole selection', out.chipFull === true],
          ['selection chip hides and controls return',
            out.chipHidden === true && out.controlsBack === true],
          ['explain sheet opens', out.sheetShown === true && out.word === 'resolve'],
          ['base meaning is simple English',
            out.definition.indexOf('solve a problem') >= 0],
          ['context meaning is shown', out.context.indexOf('In this sentence') >= 0],
          ['sentence quote is marked with a line',
            out.quote.indexOf('We resolved the issue quickly.') >= 0],
          ['synonyms are clickable chips', out.chipCount >= 4],
          ['tags show part of speech and level', out.tags.indexOf('verb') >= 0 && out.tags.indexOf('B1') >= 0],
          ['origin and meaning map are available', out.originVisible === true],
          ['rus is available but not loaded', out.rusEnabled === true],
          ['lookup goes to recent', out.recentCount >= 1],
          ['synonym opens its own card', out.synWord === 'settle' && out.backShown === true],
          ['back returns to the word', out.backWord === 'resolve' && out.backHidden === true],
          ['rus gives translations', out.rusText.indexOf('решить') >= 0 && out.rusOn === true],
          ['origin section loads', out.originText.indexOf('Latin') >= 0],
          ['meaning map has all seven blocks', out.mapBlocks === 7],
          ['save word stores the card', out.savedCount === 1 && out.saveStar === '★'],
          ['lookup opens with history', out.lookupShown === true && out.recentItems >= 2],
          ['saved list shows the word', out.savedItems === 1],
          ['saved card opens offline', out.savedOpen === 'resolve'
            && out.savedPreloaded.indexOf('solve a problem') >= 0],
          ['manual input creates a card', out.manualWord === 'take off'],
          ['free sentence hides origin and map',
            out.sentenceOriginHidden === true && out.sentenceMapHidden === true
            && out.sentenceNote === true],
          ['free phrase dims origin and map',
            out.freeOriginDisabled === true && out.freeMapDisabled === true
            && out.freeButtonsVisible === true],
          ['cache avoids a second request', out.cacheHit === true],
          ['missing key is detected', out.noKey === 'no-key'],
        ];
        out.checks = checks.map(x => x[0] + ': ' + (x[1] ? 'ok' : 'FAIL'));
        out.failedChecks = checks.filter(x => !x[1]).map(x => x[0]);
        return out;
      };
    `);
    dom.window.__runDictTest().then(out => {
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
