'use strict';

// Shared by the desktop and the phone interface.

function make(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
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
      parent.append(make('pre', '', part.trimEnd()));
      return;
    }
    let list = null;
    for (const line of part.split('\n')) {
      const item = line.match(/^\s*(?:[-*]|(\d+)\.)\s+(.*)/);
      if (item) {
        const tag = item[1] ? 'ol' : 'ul';
        if (!list || list.localName !== tag) {
          list = make(tag);
          parent.append(list);
        }
        const row = make('li');
        addInline(row, item[2]);
        list.append(row);
      } else {
        list = null;
        if (!line.trim()) continue;
        const heading = line.match(/^#+\s+(.*)/);
        const paragraph = make('p');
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

// What a step does, in plain words. Typed text is left out, because it can be private.

const shorten = text => {
  text = String(text ?? '').replace(/\s+/g, ' ').trim();
  return text.length > 60 ? text.slice(0, 59) + '…' : text;
};
const fileName = path => shorten(String(path ?? '').split(/[\\/]/).filter(Boolean).at(-1));
const siteName = url => {
  try { return shorten(new URL(url).hostname.replace(/^www\./, '')) || shorten(url); } catch { return shorten(url); }
};
// "Reading report.pdf", or "Reading a file" while the name is missing
const named = (verb, name, otherwise) => `${verb} ${name || otherwise}`;

const ACTIONS = {
  browser_back: () => 'Going back a page',
  browser_click: () => 'Clicking on the web page',
  browser_close: () => 'Closing the browser',
  browser_open: a => named('Opening', siteName(a.url), 'a web page'),
  browser_read: () => 'Reading the web page',
  browser_screenshot: () => 'Looking at the web page',
  browser_scroll: () => 'Scrolling the web page',
  browser_switch_tab: () => 'Switching tabs',
  browser_tabs: () => 'Checking the open tabs',
  browser_type: () => 'Typing on the web page',
  cancel_scheduled_task: () => 'Cancelling a scheduled task',
  click_element: () => 'Clicking in the window',
  click_screen: a => named('Clicking', shorten(a.target), 'on the screen'),
  click_screenshot: a => named('Clicking', shorten(a.target), 'on the screen'),
  close_window: () => 'Closing a window',
  copy_item: a => named('Copying', fileName(a.source), 'a file'),
  create_folder: a => named('Creating the folder', fileName(a.path), ''),
  delete_item: a => named('Deleting', fileName(a.path), 'a file'),
  drag_mouse: () => 'Dragging with the mouse',
  end_process: () => 'Ending a program',
  find_files: a => named('Looking for files in', fileName(a.folder), 'a folder'),
  focus_window: () => 'Switching to a window',
  forget: () => 'Forgetting a saved fact',
  get_volume: () => 'Checking the volume',
  inspect_window: () => 'Looking at a window',
  list_apps: a => a.search ? `Looking for the app ${shorten(a.search)}` : 'Checking the installed apps',
  list_folder: a => named('Looking in', fileName(a.path), 'a folder'),
  list_processes: () => 'Checking the running programs',
  list_scheduled_tasks: () => 'Checking the scheduled tasks',
  list_services: () => 'Checking the system services',
  list_windows: () => 'Checking the open windows',
  look_at_screen: () => 'Looking at the screen',
  move_item: a => named('Moving', fileName(a.source), 'a file'),
  move_window: () => 'Moving a window',
  open_app: a => named('Opening', shorten(a.name), 'an app'),
  open_settings: () => 'Opening the system settings',
  open_target: a => named('Opening', /^https?:/i.test(a.target) ? siteName(a.target) : fileName(a.target), 'a file'),
  power_action: a => named('Power:', shorten(a.action).replaceAll('_', ' '), 'changing the state'),
  press_keys: a => named('Pressing', shorten(a.keys), 'keys'),
  read_clipboard: () => 'Reading the clipboard',
  read_element: () => 'Reading from the window',
  read_skill: a => named('Reading the skill', shorten(a.name), ''),
  read_text_file: a => named('Reading', fileName(a.path), 'a file'),
  recall: () => 'Checking what it remembers',
  remember: () => 'Remembering this',
  run_command: () => 'Running a command',
  save_skill: a => named('Saving the skill', shorten(a.name), ''),
  schedule_task: () => 'Scheduling a task',
  scroll: () => 'Scrolling',
  set_brightness: a => named('Setting the brightness to', `${a.percent}%`),
  set_element_text: () => 'Filling in a field',
  set_theme: a => named('Changing the theme to', shorten(a.theme)),
  set_volume: a => a.percent == null ? 'Changing the sound' : `Setting the volume to ${a.percent}%`,
  set_window_state: () => 'Changing a window',
  system_info: () => 'Checking this computer',
  type_text: () => 'Typing',
  user_folders: () => 'Finding your folders',
  wait_until: () => 'Waiting until it is ready',
  write_clipboard: () => 'Copying to the clipboard',
  write_text_file: a => named('Writing', fileName(a.path), 'a file'),
};

// Commands come with a few words from the AI. Plugins have only their name.
function actionLabel(name, values) {
  const known = Object.hasOwn(ACTIONS, name) ? ACTIONS[name](values ?? {}).trim() : toolLabel(name);
  return ['run_command', 'wait_until'].includes(name) && shorten(values?.about) || known;
}

// The steps of a task share one line. A click on it shows all of them. Both pages have their
// own append, attempt, show and ask.

let work = null;  // The line of the task that is shown last, until the task ends
let startedAt = 0;  // Unknown for a task that began before this page was opened
let lastRequest = '';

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
  return seconds < 60 ? ` · ${seconds} s` : ` · ${Math.floor(seconds / 60)} min ${seconds % 60} s`;
}

function renderWork() {
  if (!work) return;
  const step = [...work.querySelectorAll('.step.running')].at(-1);
  const count = countSteps();
  const text = (step ? step.dataset.label : 'Thinking') + '…' + (count ? ` · step ${count}` : '');
  const line = work.querySelector('.work-text');
  if (line.textContent !== text) line.textContent = text;
  work.querySelector('.work-time').textContent = duration();
  const flyout = document.getElementById('flyout-text');  // Only on the computer
  if (step && flyout) flyout.textContent = text + duration();
}
setInterval(renderWork, 1000);

function finishWork(outcome = 'Finished') {
  if (!work) return;
  const count = countSteps();
  work.className = 'work' + (outcome === 'Failed' ? ' failed' : '');
  work.querySelectorAll('.step.running').forEach(step => { step.className = 'step'; });
  work.querySelector('.work-text').textContent = !count ? outcome
    : `${outcome} ${outcome === 'Finished' ? 'in' : 'after'} ${count} ${count === 1 ? 'step' : 'steps'}`;
  work.querySelector('.work-time').textContent = duration();
  work = null;
  startedAt = 0;
}

function addStep(item) {
  const box = openWork();
  // The AI went on after a step that did not work.
  box.querySelectorAll('.step.retry').forEach(step => {
    step.firstChild.textContent = `↻ ${step.dataset.label} – tried another way`;
  });
  const step = make('details', 'step running');
  step.dataset.call = item.id;
  step.dataset.label = actionLabel(item.tool, item.arguments);
  step.append(make('summary', '', step.dataset.label));
  if (Object.keys(item.arguments).length)
    step.append(make('pre', '', JSON.stringify(item.arguments, null, 2)));
  box.append(step);
  renderWork();
  return step;
}

function finishStep(step, item) {
  const refused = !item.ok && item.summary.includes('The user did not approve');
  step.className = 'step' + (item.ok || refused ? '' : ' retry');
  step.firstChild.textContent = item.ok ? `✓ ${step.dataset.label}`
    : `${refused ? '–' : '↻'} ${step.dataset.label} – ${refused ? 'you did not allow it' : 'did not work'}`;
  step.append(make('pre', '', item.summary));
  renderWork();
}

const hasPaused = item => item.type === 'reply' && /^I paused after \d+ steps\./.test(item.text);

// Keeps the line up to date. True when the item is inside it and needs no message.
function trackWork(item) {
  if (item.type === 'tool') {
    finishStep(addStep(item), item);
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
  const [label, text] = hasPaused(item) ? ['Continue', 'continue']
    : item.type === 'error' ? ['Try again', lastRequest] : [];
  if (!text) return;
  document.querySelector('.follow-up')?.remove();
  const row = make('div', 'follow-up');
  const button = make('button', 'button primary', label);
  button.onclick = attempt(() => ask(text));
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
