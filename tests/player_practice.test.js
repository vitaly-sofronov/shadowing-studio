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
      window.__runPracticeTest = async function () {
        const out = {};
        DATA.key = 'Fun';
        DATA.title = 'Fun';
        DATA.phrases = Array.from({length: 8}, (_, i) => ({ en: 'p' + i, ru: '', ipa: '', notes: '' }));
        currentQuiz = {
          title: 'Fun',
          questions: [
            {id:'q1', type:'gist', text:'What is the text about?', points:['Fun matters','Simple joy'], phrases:[1,2]},
            {id:'q2', type:'detail', text:'What did he do?', points:['Walked'], phrases:[3]},
            {id:'q3', type:'detail', text:'Where?', points:['Park'], phrases:[4]},
            {id:'q4', type:'inference', text:'Why?', points:['Rest'], phrases:[5]},
          ],
        };
        practice.open = true;
        practice.item = { key: 'Fun', file: 'Fun.lesson' };
        practice.order = [0,1,2,3];
        practice.index = 0;
        practice.results = [];
        practiceEl.hidden = false;
        practiceEl.classList.add('open');
        document.getElementById('practice-question').hidden = false;
        document.getElementById('practice-summary').hidden = true;

        document.getElementById('practice-name-mover').textContent = 'Fun';
        renderPracticeQuestion();
        out.name = document.getElementById('practice-name-mover').textContent;
        out.type = document.getElementById('practice-type').textContent;
        out.qtext = document.getElementById('practice-qtext').textContent;
        out.dots = document.querySelectorAll('#practice-dots i').length;

        currentQuiz.questions[0].model = 'The text is about finding joy in small things.';
        currentQuiz.questions[0].model_audio = 'a1.mp3';
        showPracticeFeedback(currentQuiz.questions[0], 'I think it is about fun and simple joy in life.', {
          coverage: 'partial',
          covered: ['Fun matters'],
          missing: ['Simple joy'],
          grammar: [{quote:'fun and simple joy', issue:'missing article', fix:'the fun and simple joy'}],
          better: 'The text is about finding joy in small things.',
          tip: 'Add an example.',
        });
        const mark = document.querySelector('#practice-feedback mark');
        out.mark = mark ? mark.textContent : '';
        out.badge = document.querySelector('#practice-feedback .practice-badge').textContent;
        out.checked = document.getElementById('practice-question').classList.contains('is-checked');
        out.retryBtn = Array.from(document.querySelectorAll('#practice-feedback button')).some(b => b.textContent === 'Try again');
        out.expected = !!document.querySelector('#practice-feedback details.practice-exp');
        const modelBtn = document.querySelector('#practice-feedback #practice-model-play');
        out.modelBtn = modelBtn ? modelBtn.textContent.trim() : '';
        // Фразы «Replay the phrase» раскрываются и показывают текст (как Model answer)
        const phToggle = document.querySelector('#practice-feedback .practice-phrase .practice-model-toggle');
        const phText = document.querySelector('#practice-feedback .practice-phrase .practice-phrase-text');
        out.phraseCount = document.querySelectorAll('#practice-feedback .practice-phrase').length;
        out.phraseHiddenBefore = phText.hidden;
        phToggle.click();
        out.phraseOpen = !phText.hidden;
        out.phraseText = phText.textContent;
        out.results = practice.results.length;

        practice.index = 1;
        pickSelfCheck('full');
        practice.index = 2;
        pickSelfCheck('none');
        practice.index = 3;
        pickSelfCheck('partial');

        showPracticeSummary();
        out.summaryStats = Array.from(document.querySelectorAll('#practice-summary-stats .practice-stat')).map(x => x.textContent);
        out.summaryText = document.getElementById('practice-summary-text').textContent;
        out.sumRows = document.querySelectorAll('#practice-summary-list .practice-sumrow').length;
        out.weakText = document.getElementById('practice-weak').textContent;
        out.weakHidden = document.getElementById('practice-weak').hidden;
        out.historyHiddenBefore = document.getElementById('practice-history').hidden;

        const rowBtn = document.querySelector('#practice-summary-list .practice-sumrow > button');
        rowBtn.click();
        out.rowOpen = document.querySelector('#practice-summary-list .practice-sumrow').classList.contains('open');
        out.detailText = document.querySelector('#practice-summary-list .practice-sumrow .detail').textContent.slice(0, 80);
        out.detailHasModel = document.querySelector('#practice-summary-list .practice-sumrow .detail').textContent.indexOf('Model answer') >= 0;

        retryWeakPractice();
        out.weakOrder = practice.order.join(',');
        out.weakIndex = practice.index;
        out.dotsAfterWeak = document.querySelectorAll('#practice-dots i').length;

        restartPractice();
        out.restartOrder = practice.order.length;
        out.restartResults = practice.results.length;

        practice.results = [];
        practice.order = [0,1,2,3];
        practice.results.push({index:0, coverage:'full'}, {index:1, coverage:'partial'}, {index:2, coverage:'none'}, {index:3, coverage:'full'});
        practice.index = 3;
        localStorage.setItem('ss-player:practice-mode','strict');
        showPracticeSummary();
        out.strictText = document.getElementById('practice-summary-text').textContent;
        out.historyRows = document.querySelectorAll('#practice-history .practice-sumrow').length;
        out.historyTitle = (document.querySelector('#practice-history .practice-hist-title') || {}).textContent || '';
        const hs = document.querySelector('#practice-history .practice-sumrow small');
        out.historyCounts = hs ? hs.textContent : '';
        const hrow = document.querySelector('#practice-history .practice-sumrow > button');
        if (hrow) hrow.click();
        out.historyOpen = document.querySelector('#practice-history .practice-sumrow').classList.contains('open');
        out.histStore = JSON.parse(localStorage.getItem('ss-player:practice:Fun') || '[]').length;

        localStorage.setItem('ss-player:practice-mode','soft');
        practice.order = [2, 0];
        practice.index = 0;
        out.mapQ = practiceQ().id;

        document.getElementById('groq-key').value = 'g';
        document.getElementById('deepseek-key').value = 'd';
        document.getElementById('ai-keys-test').click();
        await new Promise(r => setTimeout(r, 50));
        out.keysStatus = document.getElementById('ai-keys-status').textContent;

        // --- Список уроков: значок Practice и корзина ---
        DATA.key = 'Fun';
        lessons = [
          { key: 'Fun', title: 'Fun', data: { phrases: [{ t0: 0, t1: 1 }], duration: 60 }, added: 5, stamp: 's1', quiz: true, quizStamp: '111' },
          { key: 'Other', title: 'Other', data: { phrases: [], duration: 30 }, added: 2, stamp: 's2', quiz: false },
        ];
        document.getElementById('sheet').classList.add('shown');
        localStorage.setItem('ss-player:practice:Fun', JSON.stringify([{
          at: 1, total: 4, complete: true, quizStamp: '111',
          results: [{index:0,coverage:'full'},{index:1,coverage:'partial'},{index:2,coverage:'none'},{index:3,coverage:'full'}],
        }]));
        refreshLessons();
        out.rows = document.querySelectorAll('#lessons .lesson').length;
        out.noTrashIcon = document.querySelectorAll('#lessons .lesson-del').length === 0;
        out.hasTrashAction = !!document.querySelector('#lessons .lesson-action.trash');
        out.iconColors = Array.from(document.querySelectorAll('#lessons .lesson-practice'))
          .map(x => x.className.replace('lesson-practice', '').trim());

        localStorage.setItem('ss-player:practice:Fun', JSON.stringify([{
          at: 1, total: 4, complete: true,
          results: [{index:0,coverage:'full'},{index:1,coverage:'full'},{index:2,coverage:'full'},{index:3,coverage:'full'}],
        }]));
        refreshLessons();
        out.green = document.querySelector('.lesson.current .lesson-practice').className.replace('lesson-practice', '').trim();

        localStorage.setItem('ss-player:practice:Fun', JSON.stringify([{
          at: 1, total: 4, complete: false,
          results: [{index:0,coverage:'full'}],
        }]));
        refreshLessons();
        out.unfinished = document.querySelector('.lesson.current .lesson-practice').className.replace('lesson-practice', '').trim();

        localStorage.setItem('ss-player:practice:Fun', JSON.stringify([{
          at: 1, total: 4, complete: true,
          results: [{index:0,coverage:'none'},{index:1,coverage:'none'},{index:2,coverage:'none'},{index:3,coverage:'none'}],
        }]));
        refreshLessons();
        out.red = document.querySelector('.lesson.current .lesson-practice').className.replace('lesson-practice', '').trim();

        // Вопросы пересозданы — старая оценка недействительна
        localStorage.setItem('ss-player:practice:Fun', JSON.stringify([{
          at: 1, total: 4, complete: true, quizStamp: '999',
          results: [{index:0,coverage:'full'},{index:1,coverage:'full'},{index:2,coverage:'full'},{index:3,coverage:'full'}],
        }]));
        refreshLessons();
        out.staleQuiz = document.querySelector('.lesson.current .lesson-practice').className.replace('lesson-practice', '').trim();

        lessons[1].trashed = true;
        trashMode = true;
        refreshLessons();
        out.trashAction = !!document.querySelector('#lessons .lesson-action.restore');
        out.trashIcons = document.querySelectorAll('#lessons .lesson-practice').length;
        trashMode = false;
        refreshLessons();

        // Текстовый ответ: отдельная формулировка промпта и повтор после 500
        let lastUserMessage = '';
        let deepseekCalls = 0;
        const realFetch = window.fetch;
        window.fetch = async (url, opts) => {
          if (String(url).indexOf('api.deepseek.com') >= 0) {
            deepseekCalls += 1;
            lastUserMessage = JSON.parse(opts.body).messages[1].content;
            if (deepseekCalls === 1) {
              return { ok: false, status: 500, text: async () => 'oops', json: async () => ({}) };
            }
            return {
              ok: true, status: 200,
              json: async () => ({ choices: [{ message: { content:
                '{"coverage":"full","covered":[],"missing":[],"grammar":[],"better":"","tip":""}' } }] }),
            };
          }
          return { ok: false, status: 404, text: async () => '', json: async () => ({}) };
        };
        const ev = await evaluateAnswer(currentQuiz.questions[0], 'I wrote this', true);
        out.typedPrompt = lastUserMessage.indexOf('written answer') >= 0;
        out.retryCalls = deepseekCalls;
        out.evalCoverage = ev.coverage;
        window.fetch = realFetch;

        // Возобновление незавершённой сессии
        practice.open = false;
        practice.results = [];
        localStorage.setItem('ss-player:practice-session:Fun', JSON.stringify({
          at: Date.now(), quizStamp: '', order: [0,1,2,3], index: 1,
          results: [{index:0, coverage:'full', transcript:'x'}],
          drafts: {1: 'my draft'}, textMode: true,
        }));
        openPractice();
        out.resumeIndex = practice.index;
        out.resumeResults = practice.results.length;
        out.resumeTextMode = practice.textMode;
        out.resumeDraft = document.getElementById('practice-text').value;
        out.resumeChecked = document.getElementById('practice-question').classList.contains('is-checked');
        out.resumeDots = Array.from(document.querySelectorAll('#practice-dots i')).map(x => x.className);
        closePractice();
        out.resumeKept = !!localStorage.getItem('ss-player:practice-session:Fun');

        // Закрыли после ответа на все вопросы — попытка завершена
        localStorage.removeItem('ss-player:practice-session:Fun');
        localStorage.removeItem('ss-player:practice:Fun');
        practice.open = true;
        practice.saved = false;
        practice.order = [0,1,2,3];
        practice.results = [0,1,2,3].map(i => ({index:i, coverage:'full'}));
        closePractice();
        const closeHist = JSON.parse(localStorage.getItem('ss-player:practice:Fun') || '[]');
        out.closeComplete = !!(closeHist[0] && closeHist[0].complete);
        out.closeCleared = !localStorage.getItem('ss-player:practice-session:Fun');

        // Листание в обе стороны при любых статусах
        practice.open = true;
        practice.saved = false;
        practice.resumed = false;
        practice.order = [0,1,2,3];
        practice.results = [0,1,2,3].map(i => ({index:i, coverage:'full'}));
        practice.index = 0;
        showPracticeSummary();
        leavePracticeSummary(0);
        out.navFromSummaryFirst = practice.index;
        out.navSummaryHidden = document.getElementById('practice-summary').hidden;
        // Вопрос открыт заново, но ответ на него сохранён — показываем его результат
        out.navAnsweredCard = document.getElementById('practice-question').classList.contains('is-checked');
        out.navAnsweredBtns = Array.from(document.querySelectorAll('#practice-feedback button')).map(b => b.textContent).join('|');
        gotoPractice(3);
        out.navLast = practice.index;
        out.navLastBtn = Array.from(document.querySelectorAll('#practice-feedback button')).map(b => b.textContent).join('|');
        gotoPractice(4);
        out.navFinish = !document.getElementById('practice-summary').hidden;
        leavePracticeSummary(3);
        out.navFromSummaryLast = practice.index;
        // Отвеченный вопрос показывает сохранённый результат
        practice.results = [{index:0, coverage:'full', transcript:'x'}];
        gotoPractice(0);
        out.navSaved = document.getElementById('practice-question').classList.contains('is-checked');
        // Возобновлённая сессия больше не показывает карточку «Continued…»
        practice.resumed = true;
        gotoPractice(1);
        out.navNoResumeCard = document.getElementById('practice-feedback').hidden || document.getElementById('practice-feedback').textContent.indexOf('Continued from your last attempt') < 0;
        // Кнопка в строке итога открывает нужный вопрос
        practice.results = [0,1,2,3].map(i => ({index:i, coverage:'full'}));
        showPracticeSummary();
        const openBtns = document.querySelectorAll('#practice-summary-list .practice-sumrow .detail .practice-pill');
        out.navRowBtn = openBtns.length;
        openBtns[2].click();
        out.navRowOpen = practice.index;
        return out;
      };
    `);
    dom.window.__runPracticeTest().then(out => {
      console.log(JSON.stringify(out, null, 1));
      process.exit(0);
    }).catch(e => {
      console.error('TEST FAILED:', e && e.stack || e);
      process.exit(1);
    });
  } catch (e) {
    console.error('INJECT FAILED:', e && e.stack || e);
    process.exit(1);
  }
}, 1500);
