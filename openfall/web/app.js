'use strict';

const $ = id => document.getElementById(id);
let token = sessionStorage.getItem('token') || '';

let state = null;
let engine = null;  // The AI that was found, or what is missing
let conversation = null;
let busy = false;
let recording = 'off';
let running = null;  // The chat whose task is running
shownSource = 'computer';
let audio = null;
let speechNumber = 0;

const EXAMPLES = [
  ['sound', 'Set the volume to 30%'],
  ['disk', 'How much free space is left on this computer?'],
  ['file', 'Find the newest PDF in my Downloads folder'],
];

async function api(method, path, body) {
  const response = await fetch('/api/' + path, {
    method,
    headers: {'X-OpenFall-Token': token, 'Content-Type': 'application/json'},
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(typeof data.detail === 'string' ? data.detail : 'Check the values and try again.');
  }
  return response;
}
const getJson = async (method, path, body) => (await api(method, path, body)).json();

let noticeTimer;
function notice(text) {
  $('notice').textContent = text;
  $('flyout-text').textContent = text;
  $('notice').hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { $('notice').hidden = true; }, 8000);
}
const attempt = action => async event => {
  try { await action(event); } catch (error) { notice(error.message); }
};

// Messages

function append(element) {
  const box = $('messages');
  box.querySelector('.welcome')?.remove();
  const nearEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 150;
  box.append(element);
  if (nearEnd) box.scrollTop = box.scrollHeight;
}

function show(item) {
  if (trackWork(item)) return;
  if (item.type === 'user') { append(userMessage(item)); return; }
  if (item.type === 'file') { append(sentFile(item)); return; }
  const message = make('div', 'message ' + item.type);
  addFormatted(message, item.text);
  if (item.type === 'reply') {
    const read = make('button', 'read quiet', 'Read aloud');
    read.onclick = attempt(() => speak(item.text));
    message.append(read);
  }
  append(message);
  offerNext(item);
}

async function findEngine() {
  engine = null;
  showSpeed();
  if (conversation === null) showWelcome();
  engine = await getJson('GET', 'engine');
  showSpeed();
  showFreeLeft();
  if (conversation === null) showWelcome();
}

// Shown when no AI was found. Installing and signing in happen in Anthropic's own window.
function setupCard() {
  const card = make('div', 'setup');
  card.append(make('p', '', engine.problem));
  const actions = make('div', 'actions');
  const add = (label, action, primary) => {
    const button = make('button', primary ? 'primary' : '', label);
    button.onclick = attempt(action);
    actions.append(button);
  };
  if (engine.claude_code) add('Sign in to Claude Code', () => api('POST', 'setup', {action: 'login'}), true);
  else add('Install Claude Code', () => api('POST', 'setup', {action: 'install'}), true);
  // Claude comes first. This is for people who do not have it.
  add('Connect free AI', connectFree);
  add('Use an API key', openSettings);
  add('Check again', findEngine);
  card.append(actions, make('p', 'engine', FREE_NOTE));
  return card;
}

const FREE_NOTE = 'The free AI uses your own free OpenRouter account and has a daily limit. ' +
  'Your messages and screenshots go to free AI services, which may keep them and train on them.';
async function connectFree() {
  await api('POST', 'free/connect');
  notice('Sign in and agree in your browser, then come back here.');
}

// How many requests the free AI still allows today.
async function showFreeLeft() {
  const box = $('free-left');
  if (engine?.provider !== 'free') { box.hidden = true; return; }
  const today = await getJson('GET', 'free').catch(() => null);
  box.hidden = !today || engine?.provider !== 'free';
  if (today) box.textContent = `${today.left} of ${today.limit} free requests left today`;
}

function showWelcome() {
  work = null;
  const box = make('div', 'welcome');
  const mark = make('img', 'mark');
  mark.src = '/web/icon.png';
  mark.alt = '';
  box.append(mark, make('h1', '', 'What should your computer do?'));
  if (!engine) {
    box.append(make('p', '', 'Looking for an AI on this computer…'));
  } else if (!engine.ready) {
    box.append(setupCard());
  } else {
    box.append(make('p', '', 'Type, speak or drop a file here, in any language.'));
    box.append(make('p', 'engine', `Using ${engine.label}${engine.model ? ': ' + engine.model : ''}`));
    const examples = make('div', 'examples');
    for (const [sign, text] of EXAMPLES) {
      const button = make('button');
      button.append(icon(sign), make('span', '', text));
      button.onclick = attempt(() => ask(text));
      examples.append(button);
    }
    box.append(examples, make('p', 'downloads'));
  }
  if (state.limits) box.append(make('p', 'engine', state.limits));
  $('messages').replaceChildren(box);
  showDownloads();
}

// How often OpenFall was downloaded, according to GitHub. It counts up the first time.
let downloads = null;
let counted = false;
function showDownloads() {
  const line = document.querySelector('.downloads');
  if (!line || !downloads) return;
  const write = count => { line.textContent = `${count.toLocaleString()} ${count === 1 ? 'download' : 'downloads'} so far`; };
  if (counted || matchMedia('(prefers-reduced-motion: reduce)').matches) { write(downloads); return; }
  counted = true;
  const began = performance.now();
  const step = now => {
    const part = Math.min((now - began) / 1400, 1);
    write(Math.round(downloads * (1 - (1 - part) ** 3)));
    if (part < 1 && line.isConnected) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

// Chats

function renderChats() {
  const chats = state.conversations.filter(chat => chat.source === shownSource);
  $('sources').replaceChildren(sourceTabs(state.conversations, renderChats));
  $('chats').replaceChildren(...chats.map(chat => {
    const row = make('div', 'chat' + (chat.id === conversation ? ' active' : ''));
    const open = make('button', '', chat.title);
    open.title = chat.title;
    open.onclick = attempt(() => openChat(chat.id));
    const remove = make('button');
    remove.append(icon('close'));
    remove.setAttribute('aria-label', 'Delete chat: ' + chat.title);
    remove.onclick = attempt(async () => {
      if (!confirm('Delete this chat permanently?')) return;
      await api('DELETE', 'conversations/' + chat.id);
      if (chat.id === conversation) newChat();
      await refresh();
    });
    row.append(open, remove);
    if (chat.id === running) open.append(make('i', 'dot'));
    return row;
  }));
  if (!chats.length) $('chats').append(make('p', 'none', shownSource === 'phone'
    ? 'Chats that you start on a phone will be here.' : 'Your chats will be here.'));
}

async function refresh() {
  state = await getJson('GET', 'state');
  renderChats();
}

function newChat() {
  conversation = null;
  stopSpeaking();
  showWelcome();
  renderChats();
  document.body.classList.remove('show-chats');
  $('input').focus();
}

async function openChat(id) {
  const items = await getJson('GET', 'conversations/' + id);
  conversation = id;
  shownSource = state.conversations.find(chat => chat.id === id)?.source ?? shownSource;
  stopSpeaking();
  $('messages').replaceChildren();
  replay(items, busy);
  $('messages').scrollTop = $('messages').scrollHeight;
  renderChats();
  document.body.classList.remove('show-chats');
}

// Voice

function stopSpeaking() {
  speechNumber += 1;
  if (audio) {
    audio.pause();
    URL.revokeObjectURL(audio.src);
    audio = null;
  }
}

// The first sentence is spoken at once, while the next part is being prepared.
function speechParts(text) {
  const parts = [];
  for (const sentence of text.replace(/```[^]*?(```|$)/g, ' ').split(/(?<=[.!?])\s+|\n+/)) {
    if (!sentence.trim()) continue;
    if (parts.length > 1 && parts.at(-1).length + sentence.length < 250) parts[parts.length - 1] += ' ' + sentence;
    else parts.push(sentence);
  }
  return parts;
}

async function speak(text, voice) {
  stopSpeaking();
  const number = speechNumber;
  const parts = speechParts(text);
  const load = part => {
    const loading = part && api('POST', 'speak', {text: part, voice}).then(response => response.blob());
    loading?.catch(() => {});  // Reported when its turn comes
    return loading;
  };
  let next = load(parts[0]);
  for (let index = 0; index < parts.length; index++) {
    const blob = await next;
    if (number !== speechNumber) return false;
    next = load(parts[index + 1]);
    if (!blob.size) continue;
    if (audio) URL.revokeObjectURL(audio.src);
    audio = new Audio(URL.createObjectURL(blob));
    updateStatus();
    const player = audio;
    await new Promise((resolve, reject) => {
      player.onended = resolve;
      player.onpause = resolve;
      player.onerror = () => reject(new Error('The reply could not be played.'));
      player.play().catch(reject);
    });
    if (number !== speechNumber) return false;
  }
  stopSpeaking();
  updateStatus();
  return true;
}

async function speakThenListen(text) {
  const finished = !state.settings.speak_replies || await speak(text);
  const interrupted = !finished;
  if ($('hands-free').checked && !busy && !interrupted) await listen('start');
}

const listen = action => {
  if (action === 'start') stopSpeaking();
  const files = action === 'start' ? attached.map(file => file.id).filter(Boolean) : [];
  return api('POST', 'record', {action, conversation, files});
};

// Phone

function drawCode(rows) {
  const canvas = make('canvas', 'qr');
  const dot = 6;
  const margin = 4;  // Scanners need a quiet white border
  canvas.width = canvas.height = (rows.length + 2 * margin) * dot;
  canvas.setAttribute('role', 'img');
  canvas.setAttribute('aria-label', 'QR code to connect a phone');
  const pen = canvas.getContext('2d');
  pen.fillStyle = '#fff';
  pen.fillRect(0, 0, canvas.width, canvas.height);
  pen.fillStyle = '#000';
  rows.forEach((row, y) => [...row].forEach((on, x) => {
    if (on === '1') pen.fillRect((x + margin) * dot, (y + margin) * dot, dot, dot);
  }));
  return canvas;
}

async function renderPhone(box) {
  const phone = await getJson('GET', 'phone');
  const words = make('div');
  words.append(make('strong', '', phone.connected ? 'Phone connected' : 'Control this computer from your phone'));
  words.append(make('p', '', phone.problem || (phone.qr.length
    ? 'Scan this with the camera of an iPhone or Android phone, or with the OpenFall app. Or open the link in a browser on any computer. Each code connects one device, on any network.'
    : 'Preparing the connection. This can take ten minutes or more. The QR code appears here as soon as it works.')));
  const actions = make('div', 'actions');
  const add = (label, action) => {
    const button = make('button', '', label);
    button.type = 'button';
    button.onclick = attempt(() => action(button));
    actions.append(button);
  };
  if (phone.link) add('Copy link', async button => {
    await navigator.clipboard.writeText(phone.link);
    button.textContent = 'Copied';
  });
  if (phone.paired) add('Disconnect all', () => api('POST', 'phone/disconnect'));
  words.append(actions);
  box.replaceChildren(...(phone.qr.length ? [drawCode(phone.qr)] : []), words);
}

async function openPhone() {
  if ($('phone').open) return;
  await api('POST', 'phone/start');
  await renderPhone($('phone-details'));
  $('phone').showModal();
}
$('open-phone').onclick = attempt(openPhone);
$('close-phone').onclick = () => $('phone').close();

// Keep the window above other apps

function showPin() {
  const on = state.settings.keep_on_top;
  $('pin').setAttribute('aria-pressed', on);
  $('pin').title = on ? 'Stop keeping on top' : 'Keep on top of other windows';
}
$('pin').onclick = attempt(async () => {
  state = await getJson('PUT', 'settings', {...state.settings, keep_on_top: !state.settings.keep_on_top});
  showPin();
});

// Speed. Only Claude Code has this choice.

function showSpeed() {
  $('speed-row').hidden = engine?.provider !== 'claude-code';
  $('speed').value = state.settings.effort;
}
$('speed').onchange = attempt(async event => {
  try {
    state = await getJson('PUT', 'settings', {...state.settings, effort: event.target.value});
  } finally {
    showSpeed();  // Shows the old choice again if saving failed
  }
});

// Flyout: a small window above every other app

let flyout = false;
async function setFlyout(on) {
  if (on === flyout || !state.can_float) return;
  if (on) $('settings').close();
  await api('POST', 'flyout', {on});
  flyout = on;
  document.body.classList.toggle('mini', on);
  $('flyout').hidden = !on;
  if (!on) $('messages').scrollTop = $('messages').scrollHeight;
}

let dragFrom = null;
$('flyout').onpointerdown = event => {
  if (event.button === 0 && !event.target.closest('button')) dragFrom = [event.screenX, event.screenY];
};
$('flyout').onpointerup = () => { dragFrom = null; };
$('flyout').onpointermove = attempt(async event => {
  if (!dragFrom || Math.hypot(event.screenX - dragFrom[0], event.screenY - dragFrom[1]) < 5) return;
  dragFrom = null;
  await api('POST', 'flyout/drag');
});
$('flyout').ondblclick = attempt(async event => {
  if (!event.target.closest('button')) await setFlyout(false);
});
$('flyout-stop').onclick = attempt(async () => {
  if (busy) await api('POST', 'stop');
  else { stopSpeaking(); updateStatus(); }
});
// In the flyout a pause ends each sentence, so the button only pauses listening.
$('flyout-mic').onclick = attempt(() => listen(recording === 'listening' ? 'cancel' : 'start'));

// New versions

let putOff = [];
function showUpdate() {
  const {version, page, can_install, status, progress, problem} = state.update;
  $('update').hidden = !status && (!(problem || version) || putOff.includes(problem || version));
  $('update-text').textContent = status === 'downloading' ? `Downloading OpenFall ${version}: ${progress}%`
    : status ? 'Installing the update. OpenFall closes and opens again by itself.'
    : problem || `OpenFall ${version} is available.`;
  $('update-page').hidden = !page || Boolean(status);
  if (page) $('update-page').href = page;
  $('update-now').hidden = !can_install || Boolean(status);
  $('update-now').textContent = problem ? 'Try again' : 'Update now';
  $('update-later').hidden = Boolean(status);
}
$('update-now').onclick = attempt(() => api('POST', 'update'));
$('update-later').onclick = () => {
  putOff = [state.update.version, state.update.problem];
  showUpdate();
};

// Live events

function updateStatus(text) {
  const approvals = $('approvals').childElementCount;
  const speaking = audio !== null;
  $('status').textContent = approvals ? 'Waiting for your permission'
    : recording === 'listening' ? 'Listening…'
    : recording === 'transcribing' ? 'Understanding your speech…'
    : text || (busy ? 'Working…' : speaking ? 'Speaking…' : 'Ready');
  $('flyout-status').textContent = $('status').textContent;
  $('orb').className = recording === 'listening' ? 'listening'
    : busy || recording === 'transcribing' ? 'working' : speaking ? 'speaking' : '';
  $('flyout-stop').hidden = !busy && !speaking;
  $('flyout-mic').hidden = busy || speaking;
  $('flyout-mic').classList.toggle('listening', recording === 'listening');
  $('flyout-mic').title = recording === 'listening' ? 'Pause listening' : 'Speak';
  $('stop').hidden = !busy;
  $('send').hidden = busy;
  $('mic').disabled = busy || recording === 'transcribing';
  $('mic').classList.toggle('listening', recording === 'listening');
  $('mic').setAttribute('aria-label', recording === 'listening' ? 'Finish speaking' : 'Speak');
}

function showApproval(event) {
  if (document.querySelector(`[data-approval="${event.id}"]`)) return;
  const card = make('div', 'approval');
  card.dataset.approval = event.id;
  card.append(make('strong', '', 'Allow this?'));
  card.append(make('p', '', `${toolLabel(event.tool)}: ${event.description}`));
  if (Object.keys(event.arguments).length)
    card.append(make('pre', '', JSON.stringify(event.arguments, null, 2)));
  const actions = make('div', 'actions');
  for (const [label, approved] of [['Don’t allow', false], ['Allow once', true]]) {
    const button = make('button', approved ? 'primary' : '', label);
    button.type = 'button';
    button.onclick = attempt(() => api('POST', 'approval', {id: event.id, approved}));
    actions.append(button);
  }
  card.append(actions);
  $('approvals').append(card);
}

let returnToFlyout = false;
const handlers = {
  phone() {
    if (!state?.phone) return;
    const boxes = document.querySelectorAll('.phone-card');
    boxes.forEach(box => { if (box.isConnected) attempt(() => renderPhone(box))(); });
  },
  show_phone() { attempt(openPhone)(); },
  // The window went to the hidden icons, so the microphone must not stay on.
  hidden() {
    stopSpeaking();
    $('hands-free').checked = false;
    if (recording === 'listening') attempt(() => listen('cancel'))();
    attempt(() => setFlyout(false))();
  },
  status(event) {
    busy = event.busy;
    recording = event.recording;
    $('approvals').replaceChildren();
    event.approvals.forEach(showApproval);
  },
  recording(event) {
    recording = event.state;
    if (event.nothing_said && $('hands-free').checked && !busy) attempt(() => listen('start'))();
  },
  notice(event) { notice(event.text); },
  update(event) {
    if (!state) return;
    state.update = event;
    showUpdate();
  },
  approval(event) {
    showApproval(event);
    if (!flyout) return;
    returnToFlyout = true;  // The question needs the full window
    attempt(() => setFlyout(false))();
  },
  approval_done(event) {
    document.querySelector(`[data-approval="${event.id}"]`)?.remove();
    if (!returnToFlyout || $('approvals').childElementCount) return;
    returnToFlyout = false;
    attempt(() => setFlyout(true))();
  },
  user(event) {
    busy = true;
    running = event.conversation;
    lastRequest = {text: event.text, files: event.files.map(file => file.id)};
    filesWereSent(event.files);
    startedAt = Date.now();
    stopSpeaking();
    if (conversation === null && !event.from_phone) {  // A new chat on a phone stays there
      conversation = event.conversation;
      $('messages').replaceChildren();
    }
    refresh().catch(error => notice(error.message));
  },
  idle() {
    busy = false;
    running = null;
    if (state) renderChats();
    finishWork('Ended');
    showFreeLeft();
  },
  engine() {  // The free AI was connected in the browser
    if (!state) return;
    attempt(async () => {
      await refresh();
      if ($('settings').open) { form.provider.value = state.settings.provider; renderProviderFields(); }
      await findEngine();
      if (engine.ready) notice(`Connected. Using ${engine.label}.`);
    })();
  },
  speed(event) {  // It may have been changed on a phone
    if (!state) return;
    state.settings.effort = event.effort;
    showSpeed();
  },
};

// The answer while it is still being written.
function showPartial(text) {
  let message = document.querySelector('.message.partial');
  if (!text) { message?.remove(); return; }
  const box = $('messages');
  const nearEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 150;
  if (!message) {
    message = make('div', 'message partial');
    append(message);
  }
  message.replaceChildren();
  addFormatted(message, text);
  if (nearEnd) box.scrollTop = box.scrollHeight;
}

// What the task has used, under its last message.
function showUsage(event) {
  const about = event.estimated ? 'about ' : '';
  const requests = event.requests === 1 ? '1 AI request' : `${event.requests} AI requests`;
  const reused = event.reused ? `, ${event.reused.toLocaleString()} of them reused` : '';
  const line = make('div', 'usage', `${requests} · ${about}${(event.input + event.output).toLocaleString()} tokens${reused}`);
  line.title = 'Reused tokens are parts of the chat that the AI service still had. They cost much less.';
  append(line);
}

let lastUsage = null;
let lastReply = '';
function receive(event) {
  handlers[event.type]?.(event);
  if (event.conversation !== undefined && event.conversation === conversation) {
    showPartial(event.type === 'partial' ? event.text : '');
    if (['user', 'progress', 'reply', 'error', 'file'].includes(event.type)) show(event);
    if (event.type === 'tool_start') addStep(event);
    if (event.type === 'tool_end') {
      const steps = [...document.querySelectorAll('.step.running')];
      const step = steps.find(item => item.dataset.call === event.id);
      if (step) finishStep(step, event);
    }
    if (event.text) $('flyout-text').textContent = event.text.replace(/[*`#]/g, '');
    if (event.type === 'usage') lastUsage = event;
    if (event.type === 'idle' && lastUsage) {
      showUsage(lastUsage);
      lastUsage = null;
    }
    if (event.type === 'reply' && !event.from_phone) lastReply = event.text;
    if (event.type === 'idle' && lastReply) {
      const text = lastReply;
      lastReply = '';
      attempt(() => speakThenListen(text))();
    }
  }
  updateStatus(event.type === 'thinking' ? 'Thinking…' : '');
}

let connectedBefore = false;
let finished = false;
function connect() {
  const socket = new WebSocket(`ws://${location.host}/ws?token=${encodeURIComponent(token)}`);
  socket.onopen = attempt(async () => {
    if (connectedBefore && conversation !== null) await openChat(conversation);
    connectedBefore = true;
  });
  socket.onmessage = message => receive(JSON.parse(message.data));
  socket.onclose = () => {
    if (finished) return;
    if (state.update.status === 'installing') {  // Seen in a browser, where this page stays
      document.body.replaceChildren(make('p', 'welcome', 'OpenFall opens again after the update. You can close this page.'));
      return;
    }
    $('status').textContent = 'Reconnecting…';
    setTimeout(connect, 1500);
  };
}

// Settings

const form = $('settings-form');

function renderProviderFields() {
  const provider = form.provider.value;
  const chosen = state.providers[provider];
  $('base-url-row').hidden = !['ollama', 'custom'].includes(provider);
  form.model.placeholder = provider === 'custom' ? 'Enter a model name' : 'Chosen automatically';
  const withKey = chosen && (chosen.needs_key || provider === 'custom') ? [provider] : [];
  $('keys').replaceChildren(...withKey.map(name => {
    const details = state.providers[name];
    const row = make('div', 'key');
    if (name === 'free') {
      row.append(make('p', '', details.has_key ? 'The free AI is connected.' : FREE_NOTE));
      const connect = make('button', '', details.has_key ? 'Connect again' : 'Connect free AI');
      connect.type = 'button';
      connect.onclick = settingsAttempt(async () => {
        await api('POST', 'free/connect');
        $('test-result').textContent = 'Sign in and agree in your browser, then come back here.';
      });
      row.append(connect);
    }
    const label = make('label', '', `${details.label} key`);
    const input = make('input');
    input.type = 'password';
    input.autocomplete = 'off';
    input.dataset.provider = name;
    input.placeholder = details.key_saved ? 'Saved. Enter a new key to replace it.'
      : details.has_key ? 'Found on this computer' : 'Paste your key';
    label.append(input);
    if (name !== 'free') row.append(label);
    if (details.key_saved) {
      const remove = make('button', 'danger', 'Remove');
      remove.type = 'button';
      remove.onclick = settingsAttempt(async () => {
        await api('DELETE', 'keys/' + name);
        await refresh();
        renderProviderFields();
        attempt(findEngine)();
      });
      row.append(remove);
    }
    return row;
  }));
}

const settingsAttempt = action => async () => {
  try { await action(); } catch (error) { $('test-result').textContent = error.message; }
};

async function renderSaved(kind, action, describe) {
  const items = await getJson('GET', kind);
  $(kind).replaceChildren(...items.map(item => {
    const row = make('li');
    const remove = make('button', '', action);
    remove.type = 'button';
    remove.onclick = settingsAttempt(async () => {
      await api('DELETE', `${kind}/${item.id}`);
      await renderSaved(kind, action, describe);
    });
    row.append(make('span', '', describe(item)), remove);
    return row;
  }));
  if (!items.length) $(kind).append(make('li', '', 'Nothing yet.'));
}

async function openSettings() {
  await refresh();
  form.voice.replaceChildren(...Object.entries(state.voices).map(
    ([name, label]) => new Option(label, name)));
  form.provider.replaceChildren(new Option('Automatic', 'auto'), ...Object.entries(state.providers).map(
    ([name, details]) => new Option(details.label, name)));
  form.language.replaceChildren(
    new Option(`System language (${state.languages[state.system_language]})`, 'auto'),
    ...Object.entries(state.languages).map(([code, label]) => new Option(label, code)));
  $('about').textContent = `OpenFall ${state.version} on ${state.system}, with ${state.tools} tools. ` +
    (state.shortcut_problem ? `${state.shortcut_problem} Use the Stop button instead.`
      : 'Ctrl+Alt+Q stops a task from anywhere.');
  for (const [name, value] of Object.entries(state.settings)) {
    const field = form.elements[name];
    if (!field) continue;
    if (field.type === 'checkbox') {
      field.checked = value;
      continue;
    }
    if (field.localName === 'select' && ![...field.options].some(o => o.value === value))
      field.add(new Option(value, value));
    field.value = value;
  }
  $('test-result').textContent = $('check-result').textContent = '';
  $('plugin-errors').textContent = Object.entries(state.plugin_errors)
    .map(([file, error]) => `Plugin ${file} did not load: ${error}`).join('\n');
  renderProviderFields();
  await renderSaved('memories', 'Forget', memory => memory.text);
  await renderSaved('schedules', 'Cancel', item =>
    `${new Date(item.due).toLocaleString()} (${item.repeat}): ${item.task}`);
  $('settings').showModal();
}

async function saveSettings() {
  if (!form.reportValidity()) return false;
  const settings = {...state.settings};
  for (const name of Object.keys(settings)) {
    const field = form.elements[name];
    if (!field) continue;
    settings[name] = field.type === 'checkbox' ? field.checked
      : field.type === 'number' ? Number(field.value) : field.value.trim();
  }
  if ($('base-url-row').hidden) settings.base_url = '';
  for (const input of $('keys').querySelectorAll('input'))
    if (input.value.trim())
      await api('PUT', 'keys/' + input.dataset.provider, {key: input.value.trim()});
  state = await getJson('PUT', 'settings', settings);
  renderChats();
  renderProviderFields();
  attempt(findEngine)();
  return true;
}

form.provider.onchange = () => {
  form.model.value = '';
  form.base_url.value = '';
  $('models').replaceChildren();
  renderProviderFields();
};
form.onsubmit = event => {
  event.preventDefault();
  settingsAttempt(async () => { if (await saveSettings()) $('settings').close(); })();
};
$('close-settings').onclick = () => $('settings').close();
$('settings').onclose = stopSpeaking;
$('try-voice').onclick = settingsAttempt(() => speak(
  'Hello! I am OpenFall. Just tell me what you need.',
  form.voice.value));
$('test-connection').onclick = settingsAttempt(async () => {
  if (!await saveSettings()) return;
  $('test-result').textContent = 'Connecting…';
  const models = await getJson('GET', 'models');
  $('models').replaceChildren(...models.map(name => new Option(name, name)));
  $('test-result').textContent = models.length === 1
    ? 'Connected. 1 model is available.'
    : `Connected. ${models.length} models are available.`;
});

// Composer

function resizeInput() {
  const input = $('input');
  input.style.height = 'auto';
  input.style.height = input.scrollHeight + 'px';
  attachedChanged();
}

// On this computer a file is shown in its folder. It is not opened, because it could be a program.
const fileAction = {label: 'Show in folder', sign: 'folder', run: file => api('POST', `files/${file.id}/reveal`)};
function attachedChanged() {
  $('send').disabled = isCopying() || !($('input').value.trim() || attached.length);
}

async function ask(text, files = []) {
  if (!(text || files.length) || busy) return false;
  await api('POST', 'chat', {text, conversation, files});
  return true;
}

$('composer').onsubmit = event => {
  event.preventDefault();
  attempt(async () => {
    if (isCopying()) throw new Error('Wait until the files are copied.');
    if (!await ask($('input').value.trim(), attached.map(file => file.id))) return;
    $('input').value = '';
    resizeInput();
  })();
};
$('input').oninput = resizeInput;
prepareAttaching();
attachedChanged();
$('input').onkeydown = event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $('composer').requestSubmit();
  }
};
$('mic').onclick = attempt(() => listen(recording === 'listening' ? 'stop' : 'start'));
$('stop').onclick = attempt(() => api('POST', 'stop'));
$('hands-free').onchange = attempt(async event => {
  if (!event.target.checked) {
    if (recording === 'listening') await listen('cancel');
    return;
  }
  await setFlyout(true);
  if (!busy && recording === 'off') await listen('start');
});
$('new-chat').onclick = newChat;
$('open-settings').onclick = attempt(openSettings);
$('check-update').onclick = async () => {
  $('check-result').textContent = 'Looking…';
  try {
    const {version} = await getJson('POST', 'update/check');
    putOff = [];
    showUpdate();
    $('check-result').textContent = version ? `OpenFall ${version} is available.` : 'This is the newest version.';
  } catch (error) {
    $('check-result').textContent = error.message;
  }
};
$('quit').onclick = settingsAttempt(async () => {
  await api('POST', 'quit');
  document.body.replaceChildren(make('p', 'welcome', 'OpenFall is closed. You can close this page.'));
  finished = true;
});
$('menu').onclick = () => document.body.classList.toggle('show-chats');

attempt(async () => {
  const code = location.hash.slice(1);
  history.replaceState(null, '', '/');
  if (code) {
    token = (await getJson('POST', 'open', {code})).token;
    sessionStorage.setItem('token', token);
  }
  await refresh();
  $('pin').hidden = !state.can_pin;
  showPin();
  showUpdate();
  $('open-phone').hidden = !state.phone;
  newChat();
  connect();
  getJson('GET', 'downloads').then(({count}) => {
    downloads = count;
    showDownloads();
  }).catch(() => {});  // Only a nice thing to know
  await findEngine();
})();
// Installing or signing in happens in another window, so look again on the way back.
window.onfocus = () => { if (engine && !engine.ready) attempt(findEngine)(); };
