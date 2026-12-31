'use strict';

// Shared by the desktop and the phone interface.

// Languages. The code holds the English words, and words-ar.json and so on what they are in
// the other languages. Words that are missing there stay English.

const INTERFACES = {en: 'English', ar: 'العربية', hi: 'हिन्दी', ml: 'മലയാളം'};
const FROM_THE_RIGHT = ['ar'];
let words = {};
let patterns = [];  // For messages of the program with a part that changes
let locale = [];  // For dates and numbers. Empty means as in the system

// In a text from the right, a name in Latin letters must not reorder the words around it
const apart = value => document.documentElement.dir === 'rtl' ? `\u2068${value}\u2069` : value;
const fill = (text, values) => text.replace(/\{(\w+)\}/g,
  (all, name) => Object.hasOwn(values, name) ? apart(values[name]) : all);
const t = (text, values = {}) => fill(words[text] ?? text, values);

// A message that the program wrote in English
function said(text) {
  if (!text || Object.hasOwn(words, text)) return t(text ?? '');
  for (const [pattern, translated] of patterns) {
    const match = pattern.exec(text);
    if (!match) continue;
    const values = Object.entries(match.groups).map(([name, value]) => [name, words[value] ?? value]);
    return fill(translated, Object.fromEntries(values));
  }
  return text;
}

function chosenInterface(choice) {
  const wanted = [choice, ...navigator.languages.map(name => name.split('-')[0])];
  return wanted.find(name => Object.hasOwn(INTERFACES, name)) ?? 'en';
}

async function loadInterface(choice) {
  const code = chosenInterface(choice);
  if (code !== 'en') {
    const path = `/web/words-${code}.json`;
    words = await fetch(path).then(response => response.json()).catch(() => ({}));
    if (!words.English) return;  // The page stays as it is
    globalThis.caches?.open('page').then(cache => cache.add(path)).catch(() => {});  // See worker.js
    patterns = Object.entries(words).filter(([text]) => text.includes('{'))
      .sort(([one], [two]) => two.length - one.length)
      .map(([text, translated]) => [new RegExp('^' + text.replace(/[.*+?^$()|[\]\\]/g, '\\$&')
        .replace(/\{(\w+)\}/g, '(?<v$1>[^]*)') + '$'), translated.replace(/\{(\w+)\}/g, '{v$1}')]);
    locale = code === 'ar' ? 'ar-u-nu-latn' : code;
    document.documentElement.lang = code;
    document.documentElement.dir = FROM_THE_RIGHT.includes(code) ? 'rtl' : 'ltr';
  }
  const texts = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (texts.nextNode()) {
    const node = texts.currentNode;
    const text = node.data.replace(/\s+/g, ' ').trim();
    if (text) node.data = node.data.replace(/\S[^]*\S|\S/, () => t(text));
  }
  for (const name of ['title', 'placeholder', 'aria-label'])
    document.querySelectorAll(`[${name}]`).forEach(item => item.setAttribute(name, t(item.getAttribute(name))));
}

// What people write has its own direction, whatever that of the page is
function ownDirection(element) {
  element.dir = 'auto';
  return element;
}
const followText = input => { input.dir = input.value ? 'auto' : ''; };

function make(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function icon(name) {
  const [picture, use] = ['svg', 'use'].map(tag => document.createElementNS('http://www.w3.org/2000/svg', tag));
  picture.setAttribute('aria-hidden', 'true');
  use.setAttribute('href', '#i-' + name);
  picture.append(use);
  return picture;
}

// Messages. Model text is only ever inserted as text, never as HTML.

function addInline(parent, text) {
  const pattern = /`([^`]+)`|\*\*([^*]+)\*\*/g;
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    parent.append(text.slice(last, match.index));
    parent.append(match[1] ? make('code', '', match[1]) : make('strong', '', match[2]));
    last = match.index + match[0].length;
  }
  parent.append(text.slice(last));
}

function addFormatted(parent, text) {
  text.split(/```[^\n]*\n?/).forEach((part, index) => {
    if (index % 2) {
      const code = make('pre', '', part.trimEnd());
      code.dir = 'ltr';
      parent.append(code);
      return;
    }
    let list = null;
    for (const line of part.split('\n')) {
      const item = line.match(/^\s*(?:[-*]|(\d+)\.)\s+(.*)/);
      if (item) {
        const tag = item[1] ? 'ol' : 'ul';
        if (!list || list.localName !== tag) {
          list = ownDirection(make(tag));
          parent.append(list);
        }
        const row = ownDirection(make('li'));
        addInline(row, item[2]);
        list.append(row);
      } else {
        list = null;
        if (!line.trim()) continue;
        const heading = line.match(/^#+\s+(.*)/);
        const paragraph = ownDirection(make('p'));
        addInline(heading ? paragraph.appendChild(make('strong')) : paragraph, heading ? heading[1] : line);
        parent.append(paragraph);
      }
    }
  });
}

const toolLabel = name => {
  const words = name.replaceAll('_', ' ');
  return words[0].toUpperCase() + words.slice(1);
};

const approvalTitle = ({app}) => app ? t('Allow this for {name}?', {name: app}) : t('Allow this?');

// What a question for permission shows. A phone's says in words what is tapped.
function approvalDetails(event) {
  const named = event.quote === undefined && (locale.length === 0 || !Object.hasOwn(ACTIONS, event.tool));
  const text = ownDirection(make('p', '', (named ? toolLabel(event.tool) + ': ' : '') + said(event.description)));
  const details = Object.keys(event.arguments).length ? JSON.stringify(event.arguments, null, 2) : event.quote;
  return details ? [text, ownDirection(make('pre', '', details))] : [text];
}

// What a step does, in plain words. Typed text is left out, because it can be private.

const shorten = text => {
  text = String(text ?? '').replace(/\s+/g, ' ').trim();
  return text.length > 60 ? text.slice(0, 59) + '…' : text;
};
const fileName = path => shorten(String(path ?? '').split(/[\\/]/).filter(Boolean).at(-1));
const siteName = url => {
  try { return shorten(new URL(url).hostname.replace(/^www\./, '')) || shorten(url); } catch { return shorten(url); }
};
// Either the words, or the words with a name, how to find the name, and the words without one
const ACTIONS = {
  browser_back: 'Going back a page',
  browser_click: 'Clicking on the web page',
  browser_close: 'Closing the browser',
  browser_open: ['Opening {name}', a => siteName(a.url), 'Opening a web page'],
  browser_read: 'Reading the web page',
  browser_screenshot: 'Looking at the web page',
  browser_scroll: 'Scrolling the web page',
  browser_switch_tab: 'Switching tabs',
  browser_tabs: 'Checking the open tabs',
  browser_type: 'Typing on the web page',
  cancel_scheduled_task: 'Cancelling a scheduled task',
  click_element: 'Clicking in the window',
  click_screen: ['Clicking {name}', a => shorten(a.target), 'Clicking on the screen'],
  click_screenshot: ['Clicking {name}', a => shorten(a.target), 'Clicking on the screen'],
  close_window: 'Closing a window',
  copy_item: ['Copying {name}', a => fileName(a.source), 'Copying a file'],
  create_folder: ['Creating the folder {name}', a => fileName(a.path), 'Creating a folder'],
  delete_item: ['Deleting {name}', a => fileName(a.path), 'Deleting a file'],
  drag_mouse: 'Dragging with the mouse',
  end_process: 'Ending a program',
  find_files: ['Looking for files in {name}', a => fileName(a.folder), 'Looking for files'],
  focus_window: 'Switching to a window',
  forget: 'Forgetting a saved fact',
  get_volume: 'Checking the volume',
  inspect_window: 'Looking at a window',
  list_file_changes: 'Checking which files it moved',
  list_apps: ['Looking for the app {name}', a => shorten(a.search), 'Checking the installed apps'],
  list_folder: ['Looking in {name}', a => fileName(a.path), 'Looking in a folder'],
  list_processes: 'Checking the running programs',
  list_scheduled_tasks: 'Checking the scheduled tasks',
  list_services: 'Checking the system services',
  list_windows: 'Checking the open windows',
  look_at_screen: 'Looking at the screen',
  move_item: ['Moving {name}', a => fileName(a.source), 'Moving a file'],
  move_window: 'Moving a window',
  open_app: ['Opening {name}', a => shorten(a.name), 'Opening an app'],
  open_settings: 'Opening the system settings',
  open_target: ['Opening {name}', a => /^https?:/i.test(a.target) ? siteName(a.target) : fileName(a.target), 'Opening a file'],
  phone_apps: ['Looking for the app {name}', a => shorten(a.search), 'Checking the installed apps'],
  phone_open_app: ['Opening {name}', a => shorten(a.name), 'Opening an app'],
  phone_open_link: ['Opening {name}', a => /^https?:/i.test(a.link) && siteName(a.link), 'Opening a link'],
  phone_press: 'Pressing a button on the phone',
  phone_screen: ['Looking at the phone', a => a.picture, 'Reading the phone’s screen'],
  phone_scroll: 'Scrolling on the phone',
  phone_swipe: 'Swiping',
  phone_tap: 'Tapping on the phone',
  phone_tap_picture: ['Tapping {name}', a => shorten(a.target), 'Tapping on the phone'],
  phone_type: 'Typing on the phone',
  phone_wait: ['Waiting for {name}', a => shorten(a.text), 'Waiting a moment'],
  power_action: ['Power: {name}', a => shorten(a.action).replaceAll('_', ' '), 'Changing the power state'],
  press_keys: ['Pressing {name}', a => shorten(a.keys), 'Pressing keys'],
  read_clipboard: 'Reading the clipboard',
  read_element: 'Reading from the window',
  read_skill: ['Reading the skill {name}', a => shorten(a.name), 'Reading a skill'],
  read_text_file: ['Reading {name}', a => fileName(a.path), 'Reading a file'],
  recall: 'Checking what it remembers',
  remember: 'Remembering this',
  run_command: 'Running a command',
  save_skill: ['Saving the skill {name}', a => shorten(a.name), 'Saving a skill'],
  schedule_task: 'Scheduling a task',
  scroll: 'Scrolling',
  send_file: ['Sending {name}', a => fileName(a.path), 'Sending a file'],
  set_brightness: ['Setting the brightness to {name}', a => `${a.percent}%`, 'Changing the brightness'],
  set_element_text: 'Filling in a field',
  set_theme: 'Changing the theme',
  set_volume: ['Setting the volume to {name}', a => a.percent == null ? '' : `${a.percent}%`, 'Changing the sound'],
  set_window_state: 'Changing a window',
  system_info: 'Checking this computer',
  type_text: 'Typing',
  undo_file_change: 'Putting a file back',
  user_folders: 'Finding your folders',
  view_image: ['Looking at {name}', a => fileName(a.path), 'Looking at a picture'],
  wait_until: 'Waiting until it is ready',
  write_clipboard: 'Copying to the clipboard',
  write_text_file: ['Writing {name}', a => fileName(a.path), 'Writing a file'],
};

// Commands come with a few words from the AI. Plugins have only their name.
function actionLabel(name, values) {
  if (['run_command', 'wait_until'].includes(name) && values?.about) return shorten(values.about);
  if (!Object.hasOwn(ACTIONS, name)) return toolLabel(name);
  if (typeof ACTIONS[name] === 'string') return t(ACTIONS[name]);
  const [withName, find, without] = ACTIONS[name];
  const found = find(values ?? {});
  return found ? t(withName, {name: found}) : t(without);
}

// The steps of a task share one line. A click on it shows all of them. Both pages have their
// own append, attempt, show and ask.

let work = null;  // The line of the task that is shown last, until the task ends
let startedAt = 0;  // Unknown for a task that began before this page was opened
let lastRequest = {text: '', files: []};

function openWork() {
  if (work) return work;
  work = make('details', 'work running');
  const line = make('summary');
  const time = make('span', 'work-time');
  time.setAttribute('aria-hidden', 'true');  // Else it would be read out every second
  line.append(make('i', 'dot'), make('span', 'work-text'), time);
  work.append(line);
  append(work);
  return work;
}

const countSteps = () => work.querySelectorAll('.step').length;
function duration() {
  if (!startedAt) return '';
  const seconds = Math.round((Date.now() - startedAt) / 1000);
  return ' · ' + (seconds < 60 ? t('{seconds} s', {seconds})
    : t('{minutes} min {seconds} s', {minutes: Math.floor(seconds / 60), seconds: seconds % 60}));
}

function renderWork() {
  if (!work) return;
  const step = [...work.querySelectorAll('.step.running')].at(-1);
  const count = countSteps();
  const text = (step ? step.dataset.label + '…' : t('Thinking…')) + (count ? ' · ' + t('step {count}', {count}) : '');
  const line = work.querySelector('.work-text');
  if (line.textContent !== text) line.textContent = text;
  work.querySelector('.work-time').textContent = duration();
  const flyout = document.getElementById('flyout-text');  // Only on the computer
  if (step && flyout) flyout.textContent = text + duration();
}
setInterval(renderWork, 1000);

const OUTCOMES = {  // Without steps, with one, with more
  Finished: ['Finished', 'Finished in 1 step', 'Finished in {count} steps'],
  Failed: ['Failed', 'Failed after 1 step', 'Failed after {count} steps'],
  Stopped: ['Stopped', 'Stopped after 1 step', 'Stopped after {count} steps'],
  Paused: ['Paused', 'Paused after 1 step', 'Paused after {count} steps'],
  Ended: ['Ended', 'Ended after 1 step', 'Ended after {count} steps'],
};
function finishWork(outcome = 'Finished') {
  if (!work) return;
  const count = countSteps();
  work.className = 'work' + (outcome === 'Failed' ? ' failed' : '');
  work.querySelectorAll('.step.running').forEach(step => { step.className = 'step'; });
  work.querySelector('.work-text').textContent = t(OUTCOMES[outcome][Math.min(count, 2)], {count});
  work.querySelector('.work-time').textContent = duration();
  work = null;
  startedAt = 0;
}

function addStep(item) {
  const box = openWork();
  // A chat that was opened just now may show the step already
  const known = [...box.querySelectorAll('.step.running')].find(step => step.dataset.call === item.id);
  if (known) return known;
  // The AI went on after a step that did not work.
  box.querySelectorAll('.step.retry').forEach(step => {
    step.firstChild.textContent = '↻ ' + t('{step} – tried another way', {step: step.dataset.label});
  });
  const step = make('details', 'step running');
  step.dataset.call = item.id;
  step.dataset.label = actionLabel(item.tool, item.arguments);
  step.append(make('summary', '', step.dataset.label));
  if (Object.keys(item.arguments).length)
    step.append(ownDirection(make('pre', '', JSON.stringify(item.arguments, null, 2))));
  box.append(step);
  renderWork();
  return step;
}

function finishStep(step, item) {
  const refused = !item.ok && item.summary.includes('The user did not approve');
  step.className = 'step' + (item.ok || refused ? '' : ' retry');
  const label = {step: step.dataset.label};
  step.firstChild.textContent = item.ok ? '✓ ' + label.step
    : refused ? '– ' + t('{step} – you did not allow it', label) : '↻ ' + t('{step} – did not work', label);
  step.append(ownDirection(make('pre', '', item.summary)));
  renderWork();
}

const hasPaused = item => item.type === 'reply' && /^I paused after \d+ steps\./.test(item.text);

// Keeps the line up to date. True when the item is inside it and needs no message.
function trackWork(item) {
  if (item.type === 'tool') {
    const step = addStep(item);
    if (!item.running) finishStep(step, item);
    return true;
  }
  if (item.type === 'progress') {  // What the AI said between two steps
    const said = make('div', 'message progress');
    addFormatted(said, item.text);
    openWork().append(said);
    renderWork();
    return true;
  }
  if (item.type === 'user') {
    document.querySelector('.follow-up')?.remove();
    const began = startedAt;
    finishWork('Ended');  // A task from before that never got an answer
    startedAt = began;
  }
  if (item.type === 'error') finishWork('Failed');
  if (item.type === 'reply') finishWork(hasPaused(item) ? 'Paused'
    : item.text === 'Stopped by the user.' ? 'Stopped' : 'Finished');
  return false;
}

// One button under the last message, for what the user most likely wants next.
function offerNext(item) {
  const [label, request] = hasPaused(item) ? [t('Continue'), {text: t('continue'), files: []}]
    : item.type === 'error' ? [t('Try again'), lastRequest] : [];
  if (!label) return;
  document.querySelector('.follow-up')?.remove();
  const row = make('div', 'follow-up');
  const button = make('button', 'button primary', label);
  button.onclick = attempt(() => ask(request.text, request.files));
  row.append(button);
  append(row);
}

// A saved chat. The time that is running belongs to the task that is running now.
function replay(items, live) {
  const began = startedAt;
  startedAt = 0;
  work = null;
  items.forEach(show);
  if (!live) finishWork('Ended');
  startedAt = began;
  renderWork();
}

// Messages that were sent while a task was running. They start one after another. After a
// stop or a problem they are held, until the user goes on.

function showQueue(items = []) {
  const box = $('queue');
  box.hidden = !items.length;
  const line = make('div', 'queue-line');
  const held = items.some(item => item.held);
  line.append(make('strong', '', held ? t('Waiting until you continue') : t('Next')));
  if (held) {
    const go = make('button', 'button primary', t('Continue'));
    go.type = 'button';
    go.onclick = attempt(() => api('POST', 'queue/continue'));
    line.append(go);
  }
  const list = make('ul');
  for (const item of items) {
    const row = make('li');
    const text = shorten(item.text) || item.files.join(', ');
    const remove = make('button', 'file-remove');
    remove.type = 'button';
    remove.setAttribute('aria-label', t('Remove: {name}', {name: text}));
    remove.append(icon('close'));
    remove.onclick = attempt(() => api('DELETE', 'queue/' + item.id));
    row.append(ownDirection(make('span', '', text)), remove);
    list.append(row);
  }
  box.replaceChildren(line, list);
}

// While a task is running, a message can still be written and sent.
function showSend() {
  const empty = !($('input').value.trim() || attached.length);
  $('send').disabled = isCopying() || empty;
  const canStop = busy || speech !== null;
  $('send').hidden = canStop && empty;
  $('send').title = busy ? t('Send when this task is done') : t('Send');
  followText($('input'));
  $('stop').hidden = !canStop;
}

// Reading aloud, also an answer that is still being written. Each page has its own loadSpeech,
// which returns the sound of a text. The next parts are loaded while another is played.

const PART_LENGTH = 120;  // The voice service needs up to ten seconds for a long text
const PARTS_AHEAD = 3;
const SENTENCE_END = /[.!?…؟۔।]+["'”’»)\]*_]*(?=\s)|[。！？]+|\n+/gu;
const GOES_ON = /^\s*\d+\.$|(?:^|[\s.(*])(?:\p{L}|Dr|Mr|Mrs|Ms|St|vs)\.$/u;  // Such as "1." or "e.g."
const player = new Audio();
let speech = null;  // What is being read
let quiet = false;  // Nobody wants to hear the rest of this answer

// The first sentence, and how much of the text it takes. Nothing if its end is not written yet.
// Code is not read aloud.
function nextSentence(text, isWhole) {
  const code = text.indexOf('```');
  if (code === 0) {
    const end = text.indexOf('```', 3);
    if (end < 0 && !isWhole) return null;
    return ['', end < 0 ? text.length : end + 3];
  }
  const plain = code < 0 ? text : text.slice(0, code);
  for (const match of plain.matchAll(SENTENCE_END)) {
    const sentence = plain.slice(0, match.index + match[0].length);
    if (!GOES_ON.test(sentence)) return [sentence, sentence.length];
  }
  return code > 0 || (isWhole && text) ? [plain, plain.length] : null;
}

// How much of the whole text was read while it was written. It can differ at its beginning.
function alreadyRead(read, whole) {
  read = read.trimEnd();
  for (let start = 0; start < read.length; start++)
    if (whole.startsWith(read.slice(start))) return read.length - start;
  return 0;
}

function addSpeech(text, isWhole) {
  const {read} = speech;
  if (isWhole) speech.read = text.slice(0, alreadyRead(read, text));
  else if (!text.startsWith(read)) speech.read = '';
  for (let found; (found = nextSentence(text.slice(speech.read.length), isWhole));) {
    speech.read = text.slice(0, speech.read.length + found[1]);
    if (found[0].trim()) speech.waiting.push(found[0].trim());
  }
  if (isWhole) speech.read = '';
  loadNext(speech);
  speech.wake();
}
function loadNext({waiting, sounds, voice}) {
  while (waiting.length && sounds.length < PARTS_AHEAD) {
    let part = waiting.shift();  // The first sentences alone, so that they are heard soon
    while (sounds.length > 1 && waiting.length && part.length + waiting[0].length < PART_LENGTH)
      part += ' ' + waiting.shift();
    const sound = loadSpeech(part, voice);
    sound.catch(() => {});  // Reported when its turn comes
    sounds.push(sound);
  }
}
function startSpeech(voice) {
  const mine = speech = {voice, waiting: [], sounds: [], read: '', ended: false, wake() {}};
  mine.done = playSpeech(mine).catch(error => {
    if (speech !== mine) return false;
    silence();
    notice(error.message);
    return false;
  });
}
async function playSpeech(mine) {
  for (;;) {
    loadNext(mine);
    if (mine.sounds.length) {
      const sound = await mine.sounds[0];
      if (speech !== mine) return false;
      mine.sounds.shift();
      loadNext(mine);
      if (sound.size) await play(sound, mine);
    } else if (mine.ended) {
      stopSpeaking();
      updateStatus();
      return true;
    } else {
      await new Promise(resolve => { mine.wake = resolve; });
    }
    if (speech !== mine) return false;
  }
}
function play(sound, mine) {
  if (player.src) URL.revokeObjectURL(player.src);
  player.src = URL.createObjectURL(sound);
  updateStatus();
  return new Promise((resolve, reject) => {
    player.onended = resolve;
    player.onpause = () => {
      if (!player.paused || player.ended) return;  // Late news of the sound before, or the end
      if (speech === mine) silence();  // By the system, such as for a phone call
      resolve();
    };
    player.onerror = () => reject(new Error(t('The reply could not be played.')));
    player.play().catch(reject);
  });
}

// Whoever stops in the middle of an answer does not want its rest either.
function stopSpeaking() {
  if (!speech) return;
  const {wake} = speech;
  speech = null;
  quiet = true;
  player.pause();
  if (player.src) URL.revokeObjectURL(player.src);
  player.removeAttribute('src');
  wake();
}
function silence() {
  stopSpeaking();
  quiet = true;
  updateStatus();
}
function speak(text, voice) {
  stopSpeaking();
  startSpeech(voice);
  addSpeech(text, true);
  return endSpeech();
}

// A task: what the assistant writes is read in order, also its notes between the steps.
function expectAnswer() {
  quiet = false;
  if (speech) speech.ended = false;  // The answer before is still being read
}
function readAnswer({type, text}) {
  if (quiet || !['partial', 'progress', 'reply'].includes(type)) return;
  if (!speech) startSpeech();
  addSpeech(type === 'partial' ? text : said(text), type !== 'partial');
}
// Resolves when everything was read, with false if someone stopped it
async function endSpeech() {
  if (!speech) return true;
  speech.ended = true;
  speech.wake();
  return speech.done;
}

// Files. Both pages have their own api, token, and fileAction for the button on a file.

const MAX_FILES = 10;
const MAX_FILE_BYTES = 100e6;
let attached = [];  // For the next message. Without an id while they are being copied

const sizeText = bytes => bytes < 1000 ? `${bytes} B` : bytes < 1e6 ? `${Math.round(bytes / 1000)} KB` : `${(bytes / 1e6).toFixed(1)} MB`;

function fileCard(file, button) {
  const card = make('div', 'file');
  const picture = make('span', 'file-picture');
  picture.append(icon('file'));
  if (file.picture && file.id) {
    api('GET', 'files/' + file.id).then(response => response.blob()).then(blob => {
      const image = make('img');
      image.alt = '';
      image.src = URL.createObjectURL(blob);
      image.onload = () => URL.revokeObjectURL(image.src);
      picture.replaceChildren(image);
    }).catch(() => {});  // The sign for a file stays
  }
  const words = make('span', 'file-words');
  words.append(ownDirection(make('strong', '', file.name)), make('small', '', sizeText(file.size)));
  words.title = file.name;
  card.append(picture, words);
  if (button) card.append(button);
  return card;
}

// A file in the chat, which was attached or which the assistant sent
function chatFile(file) {
  const {sign, run} = fileAction;
  const label = t(fileAction.label);
  const button = make('button', 'file-button');
  button.type = 'button';
  button.append(icon(sign), make('span', '', label));
  button.setAttribute('aria-label', `${label}: ${file.name}`);
  button.onclick = attempt(() => run(file));
  return fileCard(file, button);
}

function renderAttached() {
  $('attached').replaceChildren(...attached.map(item => {
    const remove = make('button', 'file-remove');
    remove.type = 'button';
    remove.setAttribute('aria-label', t('Remove: {name}', {name: item.name}));
    remove.append(icon('close'));
    remove.onclick = () => {
      attached = attached.filter(other => other !== item);
      if (item.id) api('DELETE', 'files/' + item.id).catch(() => {});
      renderAttached();
    };
    const card = fileCard(item, remove);
    card.classList.toggle('copying', !item.id);
    return card;
  }));
  showSend();
}

async function addFiles(files) {
  const chosen = [...files];
  const big = chosen.find(file => file.size > MAX_FILE_BYTES);
  if (big) throw new Error(t('{name} is too large. The limit is 100 MB.', {name: big.name}));
  if (attached.length + chosen.length > MAX_FILES) throw new Error(t('Attach up to {count} files to one message.', {count: MAX_FILES}));
  await Promise.all(chosen.map(async file => {
    const item = {name: file.name || 'file', size: file.size};
    const failed = t('{name} could not be copied. Try again.', {name: item.name});
    attached.push(item);
    renderAttached();
    try {
      const response = await fetch('/api/files', {
        method: 'POST', body: file,
        headers: {'X-OpenFall-Token': token, 'X-File-Name': encodeURIComponent(item.name), 'Content-Type': 'application/octet-stream'},
      }).catch(() => { throw new Error(failed); });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof data.detail === 'string' ? said(data.detail) : failed);
      if (attached.includes(item)) Object.assign(item, data);
      else api('DELETE', 'files/' + data.id).catch(() => {});  // Removed meanwhile
    } catch (error) {
      attached = attached.filter(other => other !== item);
      throw error;
    } finally {
      renderAttached();
    }
  }));
}

// The files of a message that was sent leave the box.
function filesWereSent(files = []) {
  const sent = new Set(files.map(file => file.id));
  if (!attached.some(item => sent.has(item.id))) return;
  attached = attached.filter(item => !sent.has(item.id));
  renderAttached();
}
const isCopying = () => attached.some(item => !item.id);

function prepareAttaching() {
  $('attach').onclick = () => $('file-input').click();
  $('file-input').onchange = attempt(async event => {
    const files = [...event.target.files];
    event.target.value = '';  // So that the same file can be chosen again
    await addFiles(files);
  });
  $('input').addEventListener('paste', attempt(async event => {
    const files = [...event.clipboardData.files];
    if (!files.length || event.clipboardData.getData('text')) return;
    event.preventDefault();
    await addFiles(files);
  }));
  let inside = 0;  // Entering an element inside the page counts again
  const hasFiles = event => event.dataTransfer?.types.includes('Files');
  const mark = change => {
    inside = Math.max(0, change);
    document.body.classList.toggle('dropping', inside > 0);
  };
  addEventListener('dragenter', event => { if (hasFiles(event)) mark(inside + 1); });
  addEventListener('dragleave', event => { if (hasFiles(event)) mark(inside - 1); });
  addEventListener('dragover', event => { if (hasFiles(event)) event.preventDefault(); });
  addEventListener('drop', attempt(async event => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    mark(0);
    await addFiles(event.dataTransfer.files);
  }));
}

function userMessage(item) {
  const message = make('div', 'message user');
  if (item.files?.length) {
    const files = make('div', 'files');
    files.append(...item.files.map(chatFile));
    message.append(files);
  }
  if (item.text) message.append(ownDirection(make('span', '', item.text)));
  return message;
}
function sentFile(item) {
  const message = make('div', 'message sent');
  message.append(chatFile(item.file));
  return message;
}

// Looking for words in all chats. The list then shows only what was found.

let found = null;
let lookAgain = async () => {};
function prepareSearch(render) {
  let turn = 0;
  let timer;
  lookAgain = async () => {
    const text = $('search').value.trim();
    const number = ++turn;
    const chats = text ? await getJson('GET', 'search?text=' + encodeURIComponent(text)) : null;
    if (number !== turn) return;  // More was typed meanwhile
    found = chats;
    render();
  };
  $('search').oninput = () => {
    followText($('search'));
    clearTimeout(timer);
    timer = setTimeout(attempt(lookAgain), 200);
  };
}

// The newest message with the words, after a chat was opened from the results
function showMatch() {
  if (!found) return;
  const plain = text => text.normalize('NFKC').toLowerCase();
  const words = plain($('search').value).split(/[\s.,;:!?"'()]+/).filter(Boolean);
  const match = [...$('messages').querySelectorAll('.message')]
    .filter(message => words.every(word => plain(message.textContent).includes(word))).at(-1);
  if (!match) return;
  const inside = match.closest('details');
  if (inside) inside.open = true;
  match.classList.add('match');
  match.scrollIntoView({block: 'center'});
}

// What a task moved, renamed or deleted, with a way back.

const FEW_CHANGES = 3;
function undoButton(label, changes) {
  const button = make('button', 'undo', label);
  button.type = 'button';
  button.onclick = attempt(async () => {
    button.disabled = true;
    try { await api('POST', 'changes/undo', {changes: changes()}); } finally { button.disabled = false; }
  });
  return button;
}
function changesCard({items}) {
  // A chat that was opened while its task was running shows a part of them already.
  items.forEach(item => document.querySelector(`[data-change="${item.id}"]`)?.closest('.changes').remove());
  const card = make('div', 'message changes');
  const rows = items.map(item => {
    const row = make('div', 'change');
    row.dataset.change = item.id;
    const text = {
      deleted: t('Deleted {name}', item),
      moved: t('Moved {name} to {to}', item),
      renamed: t('Renamed {name} to {to}', item),
    }[item.kind];
    const words = make('span', '', text);
    words.title = item.before;
    row.append(words);
    if (item.undone) row.append(make('small', '', t('Undone')));
    else if (item.can_undo) row.append(undoButton(t('Undo'), () => [item.id]));
    else row.append(make('small', '', t('Cannot be undone')));
    return row;
  });
  card.append(...rows.slice(0, FEW_CHANGES));
  if (rows.length > FEW_CHANGES) {
    const more = make('details');
    more.append(make('summary', '', t('{count} more', {count: rows.length - FEW_CHANGES})), ...rows.slice(FEW_CHANGES));
    card.append(more);
  }
  const left = () => [...card.querySelectorAll('.change:has(.undo)')].map(row => Number(row.dataset.change));
  if (left().length > 1) {
    const all = make('div', 'undo-all');
    all.append(undoButton(t('Undo all'), left));
    card.append(all);
  }
  return card;
}
function markUndone(changes) {
  for (const id of changes) {
    const row = document.querySelector(`[data-change="${id}"]`);
    row?.querySelector('.undo')?.replaceWith(make('small', '', t('Undone')));
    const card = row?.closest('.changes');
    if (card && card.querySelectorAll('.change .undo').length < 2) card.querySelector('.undo-all')?.remove();
  }
}

// Chats that were started on the computer and on phones have a list each.

let shownSource = '';
function sourceTabs(chats, change) {
  const tabs = make('div', 'tabs');
  for (const [source, label, sign] of [['computer', t('Computer'), 'screen'], ['phone', t('Phone'), 'phone']]) {
    const button = make('button');
    button.type = 'button';
    button.setAttribute('aria-pressed', source === shownSource);
    button.append(icon(sign), make('span', '', label));
    const count = chats.filter(chat => chat.source === source).length;
    if (count) button.append(make('small', '', count));
    button.onclick = () => {
      shownSource = source;
      change();
    };
    tabs.append(button);
  }
  return tabs;
}
