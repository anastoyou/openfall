'use strict';

const $ = id => document.getElementById(id);
let token = localStorage.getItem('token') || '';
let find = JSON.parse(localStorage.getItem('find'));  // Where the computer leaves its address
let code = '';  // Gives this device its token, when the computer answers
let conversation = null;
let busy = false;
let connected = false;
let running = null;  // The chat whose task is running, when this phone knows it
let speakReplies = localStorage.getItem('speak') === 'yes';

// Connection

const REMOVED = 'This device was removed on the computer. To use it again, scan the code there.';
function askToPair(text) {
  token = '';
  find = null;
  localStorage.removeItem('token');
  localStorage.removeItem('find');
  tellApp();
  showPairing(text);
}
function showPairing(text) {
  $('pairing-text').textContent = said(text) || t('Open OpenFall on the computer, choose Phone & remote, and scan the code.');
  $('scan').hidden = !navigator.userAgent.includes('OpenFallPhone');
  $('pairing').hidden = false;
}

const PROBLEMS = {
  422: 'OpenFall on the computer is older than this page. Quit it there and open it again.',
  500: 'The computer could not do that. It may be locked.',
};
async function api(method, path, body) {
  const isData = body instanceof Blob;
  const response = await fetch('/api/' + path, {
    method,
    headers: {'X-OpenFall-Token': token, 'Content-Type': isData ? 'audio/wav' : 'application/json'},
    body: body === undefined || isData ? body : JSON.stringify(body),
  }).catch(() => { throw new Error(t('The computer did not answer.')); });
  if (response.ok) return response;
  const data = await response.json().catch(() => ({}));
  const text = typeof data.detail === 'string' ? said(data.detail)
    : t(PROBLEMS[response.status] ?? 'The computer did not answer. Try again.');
  if (response.status === 401) askToPair(text);
  throw Object.assign(new Error(text), {status: response.status});
}
const getJson = async (method, path, body) => (await api(method, path, body)).json();

let noticeTimer;
function notice(text) {
  $('notice').textContent = text;
  $('notice').hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { $('notice').hidden = true; }, 6000);
}
const attempt = action => async event => {
  try { await action(event); } catch (error) { notice(error.message); }
};

// A button shows a spinner until its work is done, and cannot be pressed twice
const withSpinner = (button, action) => attempt(async event => {
  if (button.classList.contains('loading')) return;
  button.classList.add('loading');
  try { await action(event); } finally { button.classList.remove('loading'); }
});

// Without Tailscale, OpenFall gets a new address at every start. It leaves an encrypted note about it at a
// public service. See relay.py. A paired device only waits at first. After a while without an
// answer the page also offers to scan, and goes on trying.
const RELAY = 'https://ntfy.sh';
const ADDRESS = /^https:\/\/[a-z0-9-]+\.(?:trycloudflare\.com|[a-z0-9-]+\.ts\.net)$/;
const FIND_MS = 3000;
const FIND_AGAIN_MS = 10000;
const LOST_MS = 60000;  // As in both apps
const ANSWER_MS = 15000;
let findTimer;
let lostTimer;
function expectComputer() {
  clearTimeout(findTimer);
  clearTimeout(lostTimer);
  findTimer = setTimeout(findComputer, FIND_MS);
  lostTimer = setTimeout(() => {
    if (connected || !(token || code) || document.hidden) return;
    showPairing(find
      ? t('Your computer does not answer. Check that it is on and OpenFall is running. After a restart it can take ten minutes or more. This page connects by itself.')
      : t('Your computer does not answer. If OpenFall was restarted there, choose Phone & remote on it and scan the new code. Otherwise this page connects again by itself.'));
  }, LOST_MS);
}

async function readNote(text) {
  const [nonceEnd, signLength, block] = [16, 32, 32];
  const data = Uint8Array.from(atob(text), letter => letter.charCodeAt(0));
  const bytes = Uint8Array.from(find.key.match(/../g), pair => parseInt(pair, 16));
  const key = await crypto.subtle.importKey('raw', bytes, {name: 'HMAC', hash: 'SHA-256'}, false, ['sign', 'verify']);
  const mix = (word, ...parts) => new Blob([word, ...parts]).arrayBuffer();
  const hidden = data.slice(0, -signLength);
  if (!await crypto.subtle.verify('HMAC', key, data.slice(-signLength), await mix('sign', hidden))) return null;
  const note = hidden.slice(nonceEnd);
  for (let start = 0; start < note.length; start += block) {
    const number = Uint8Array.of(start / block);
    const stream = new Uint8Array(await crypto.subtle.sign('HMAC', key, await mix('stream', hidden.slice(0, nonceEnd), number)));
    for (let i = start; i < Math.min(start + block, note.length); i++) note[i] ^= stream[i - start];
  }
  return JSON.parse(new TextDecoder().decode(note));
}

async function newAddress() {
  const response = await fetch(`${RELAY}/${find.topic}/json?poll=1&since=latest`, {signal: AbortSignal.timeout(ANSWER_MS)});
  if (!response.ok) return '';
  const lines = (await response.text()).split('\n').filter(Boolean).map(line => JSON.parse(line));
  const last = lines.filter(line => line.event === 'message').at(-1);
  const address = last && (await readNote(last.message))?.address;
  return ADDRESS.test(address) ? address : '';
}

// A browser keeps what is saved for one address only, so the choices go along.
const CHOICES = ['speak', 'language', 'interface'];
const myChoices = () => CHOICES.map(name => [name, localStorage.getItem(name)])
  .filter(([, value]) => value).map(pair => '&' + pair.map(encodeURIComponent).join('=')).join('');
function keepChoices(pairs) {
  for (const pair of pairs) {
    const [name, value] = pair.split('=').map(decodeURIComponent);
    if (CHOICES.includes(name) && /^[\w-]{1,20}$/.test(value)) localStorage.setItem(name, value);
  }
}

// The new address gives a code for this device, and its page is opened with that code. The apps
// up to version 0.4.0 refuse a link with choices, so the second try goes without them.
let leaving = false;
async function moveTo(address) {
  const response = await fetch(address + '/api/move', {method: 'POST', body: token, signal: AbortSignal.timeout(ANSWER_MS)});
  if (response.status === 401) askToPair(REMOVED);
  if (!response.ok) return false;
  const data = await response.json();
  await caches.open('page').then(cache => cache.put('/moved', new Response('yes'))).catch(() => {});
  location.replace(`${address}/#${data.code}${leaving ? '' : myChoices()}`);
  leaving = true;
  return true;
}

let finding = false;
async function findComputer() {
  if (finding) return;
  finding = true;
  while (!connected && find && !document.hidden) {
    let moves = false;
    try {
      const address = await newAddress();
      if (address && address !== location.origin) moves = await moveTo(address);
    } catch { /* No network, or the computer is not there yet */ }
    // The new page may need long to load, and another try would start it again
    await new Promise(resolve => setTimeout(resolve, moves ? LOST_MS / 2 : FIND_AGAIN_MS));
  }
  finding = false;
}

let socket = null;
function connect() {
  if (!token || (socket && socket.readyState < 2)) return;
  const current = socket = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`);
  current.onopen = () => current.send(token);
  current.onmessage = message => receive(JSON.parse(message.data));
  current.onclose = event => {
    if (current !== socket) return;
    if (connected) expectComputer();
    connected = false;
    updateStatus();
    if (event.code === 4001) askToPair(REMOVED);
    else setTimeout(connect, 2000);
  };
}
document.addEventListener('visibilitychange', () => {
  if (document.hidden) { leftAt = Date.now(); return; }
  if (!popup && Date.now() - leftAt > AGAIN_MS) opened = true;
  if (opened && connected) attempt(showLast)();
  // It may be there again, so scanning is not offered at once
  if (!connected && token && Date.now() - leftAt > LOST_MS) $('pairing').hidden = true;
  if (!connected) expectComputer();
  connect();
  watchScreen();
});

// Chat

function append(element) {
  const box = $('messages');
  box.querySelector('.welcome, .placeholder')?.remove();
  const nearEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 150;
  box.append(element);
  if (nearEnd) box.scrollTop = box.scrollHeight;
}

function show(item) {
  if (trackWork(item)) return;
  if (item.type === 'user') { append(userMessage(item)); return; }
  if (item.type === 'file') { append(sentFile(item)); return; }
  if (item.type === 'changes') { append(changesCard(item)); return; }
  const message = make('div', 'message ' + item.type);
  addFormatted(message, said(item.text));
  append(message);
  offerNext(item);
}

function showPartial(text) {
  let message = document.querySelector('.message.partial');
  if (!text) { message?.remove(); return; }
  if (!message) {
    message = make('div', 'message partial');
    append(message);
  }
  message.replaceChildren();
  addFormatted(message, text);
  $('messages').scrollTop = $('messages').scrollHeight;
}

// In the middle of an empty chat
function welcome(...content) {
  const box = make('div', 'welcome');
  box.append(...content);
  work = null;
  $('messages').replaceChildren(box);
}

let opening = 0;  // Only the chat that was chosen last is shown
function newChat() {
  opening++;
  conversation = null;
  if (connected) {
    const mark = make('img', 'mark');
    mark.src = '/web/icon.png';
    mark.alt = '';
    welcome(mark, make('strong', '', target === 'phone' ? t('What should this phone do?') : t('What should your computer do?')),
      make('p', '', about.speech ? t('Type, or tap the microphone and speak.') : t('Type, or hold the microphone and speak.')));
  } else {
    welcome(make('i', 'spinner'), make('p', '', t('Connecting to your computer…')));
  }
  showChats();
  showDots();
}

// The list of chats

let chats = null;  // Not known yet
shownSource = 'phone';
function dayOf(time) {
  const ago = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(time).setHours(0, 0, 0, 0)) / 864e5);
  return ago < 1 ? t('Today') : ago === 1 ? t('Yesterday') : ago <= 7 ? t('Last 7 days') : t('Older');
}
function showChats() {
  const current = [...chats ?? [], ...found ?? []].find(chat => chat.id === conversation);
  $('title').textContent = !$('screen').hidden ? t('Your computer') : conversation === null ? t('New chat') : current?.title ?? t('Chat');
  if (!chats) return;
  const list = [];
  let day = '';
  $('sources').replaceChildren(sourceTabs(chats, showChats));
  $('sources').hidden = Boolean(found);
  for (const chat of found ?? chats.filter(item => item.source === shownSource)) {
    if (dayOf(chat.updated) !== day) {
      day = dayOf(chat.updated);
      list.push(make('h2', '', day));
    }
    const row = make('button', 'row');
    row.append(ownDirection(make('span', '', chat.title)));
    if (chat.found) row.firstChild.append(make('small', '', chat.found));
    if (chat.id === conversation) row.setAttribute('aria-current', 'true');
    if (chat.id === running) row.append(make('i', 'spinner'));
    row.onclick = attempt(async () => {
      closeDrawer();
      await openChat(chat.id);
    });
    list.push(row);
  }
  $('chats').replaceChildren(...(list.length ? list : [make('p', '', found ? t('Nothing found.') : shownSource === 'phone' ? t('Chats that you start on a phone will be here.') : t('Chats that you start on the computer will be here.'))]));
}
function closeDrawer() {
  $('drawer').close();
  showPart(false);
}

async function refreshChats() {
  chats = (await getJson('GET', 'state')).conversations;
  await lookAgain();
  showChats();
}
$('menu').onclick = async () => {
  $('drawer').showModal();
  try {
    await refreshChats();
  } catch (error) {
    if (!chats) $('chats').replaceChildren(make('p', '', error.message));
  }
};

// How long the AI thinks before each step
function showSpeed(speed) {
  $('speed-row').hidden = !speed.available;
  $('speed').value = speed.effort;
}
const refreshSpeed = async () => showSpeed(await getJson('GET', 'speed'));
$('speed').onchange = attempt(async () => {
  try {
    showSpeed(await getJson('PUT', 'speed', {effort: $('speed').value}));
  } catch (error) {
    refreshSpeed().catch(() => {});  // Back to what the computer uses
    throw error;
  }
});
$('interface').onchange = () => {
  localStorage.setItem('interface', $('interface').value);
  location.reload();
};
$('close-drawer').onclick = () => $('drawer').close();
$('drawer').onclick = event => {  // Beside the list
  const {left, right} = $('drawer').getBoundingClientRect();
  if (event.target === $('drawer') && (event.clientX < left || event.clientX > right)) $('drawer').close();
};
for (const button of document.querySelectorAll('.new-chat')) {
  button.onclick = () => {
    closeDrawer();
    newChat();
  };
}

// Quietly after a lost connection, and otherwise with grey lines until the chat is here
let missed = false;  // Something happened in the chat while it was loaded
async function openChat(id, quiet = false) {
  const turn = ++opening;
  conversation = id;
  shownSource = [...chats ?? [], ...found ?? []].find(chat => chat.id === id)?.source ?? shownSource;
  if (!quiet) {
    const lines = make('div', 'placeholder');
    lines.setAttribute('role', 'status');
    lines.setAttribute('aria-label', t('Loading the chat'));
    for (let count = 0; count < 6; count++) lines.append(make('i', 'skeleton'));
    $('messages').replaceChildren(lines);
    work = null;
  }
  showChats();
  showDots();
  let items;
  try {
    do {
      missed = false;
      items = await getJson('GET', 'conversations/' + id);
    } while (missed && turn === opening);
  } catch (error) {
    if (turn === opening && !quiet) {
      const again = make('button', 'button', t('Try again'));
      again.onclick = attempt(() => openChat(id));
      welcome(make('p', '', t('This chat could not be opened.')), again);
    }
    throw error;
  }
  if (turn !== opening) return;
  localStorage.setItem('chat', id);
  $('messages').replaceChildren();
  replay(items, busy && (running === null || running === id));
  $('messages').scrollTop = $('messages').scrollHeight;
  if (!quiet) showMatch();
  showDots();
}

// Without an error for a chat that was deleted on the computer
async function openIfThere(id, quiet) {
  try { await openChat(id, quiet); } catch (error) {
    if (error.status !== 404) throw error;
    return false;
  }
  return true;
}

// What the app shows when it is opened: the task that is running, or the chat that was open last
// here, or the newest one of a phone. The small window is for quick requests and begins anew.
const AGAIN_MS = 10 * 60 * 1000;  // After so long, coming back counts as opening the app
let opened = !popup;
let leftAt = Infinity;
async function showLast() {
  opened = false;
  if ($('input').value || attached.length) {  // Written before, or from the share menu
    if (conversation === null) newChat();
    return;
  }
  let turn = opening;
  await refreshChats().catch(() => {});  // Without the list, there is still the chat itself
  const newest = chats?.find(chat => chat.source === 'phone')?.id;
  for (const id of [running, Number(localStorage.getItem('chat')), newest].filter(Boolean)) {
    if (turn++ !== opening) return;  // The user chose something meanwhile
    if (await openIfThere(id, id === conversation)) return;
  }
  if (turn === opening) newChat();
}

function showApproval(event) {
  if (document.querySelector(`[data-approval="${event.id}"]`)) return;
  const card = make('div', 'approval');
  card.dataset.approval = event.id;
  card.append(make('strong', '', approvalTitle(event)), ...approvalDetails(event));
  const actions = make('div', 'actions');
  for (const [label, sign, approved] of [[t('Don’t allow'), 'close', false], [t('Allow once'), 'check', true]]) {
    const button = make('button', approved ? 'button primary' : 'button');
    button.append(icon(sign), make('span', '', label));
    button.onclick = withSpinner(button, () => api('POST', 'approval', {id: event.id, approved}));
    actions.append(button);
  }
  card.append(actions);
  $('approvals').append(card);
}

// Moving dots while the computer is working on the open chat
function showDots() {
  const show = busy && (running === null || running === conversation)
    && !work && !document.querySelector('.message.partial') && !$('approvals').childElementCount;
  const box = $('messages');
  const nearEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 150;
  $('dots').hidden = !show;
  if (nearEnd) box.scrollTop = box.scrollHeight;
}

function updateStatus(text) {
  showDots();
  $('status').textContent = !connected ? t('Connecting…')
    : $('approvals').childElementCount ? t('Waiting for you')
    : recorder || listening ? t('Listening…') : text || (busy ? t('Working…') : t('Connected'));
  $('status').classList.toggle('wait', !connected || busy);
  $('show-chat').classList.toggle('alert', $('approvals').childElementCount > 0);
  if (!busy) $('stop').classList.remove('loading');
  showSend();
  showState($('approvals').childElementCount ? 'asking' : listening ? 'listening' : busy ? 'working' : speech ? 'speaking' : 'idle',
    busy ? currentStep() : speech ? answer : '');
  $('mic').hidden = busy && recorder === null;
  $('mic').disabled = !connected && recorder === null;
  $('mic').classList.toggle('loading', writing);
  $('mic').classList.toggle('listening', recorder !== null || listening);
}

const askedHere = new Set();  // Chats with a message from this page, which reads the answers aloud
let onPhone = false;  // Whether it operates the phone
const handlers = {
  async status(event) {
    connected = true;
    offerControl();
    $('pairing').hidden = true;
    busy = event.busy;
    running = event.running ?? null;
    $('approvals').replaceChildren();
    event.approvals.forEach(showApproval);
    showQueue(event.queue);
    if (!busy) endSpeech();  // The end may have been missed
    const id = conversation;
    if (opened) await showLast();
    else if (id === null) newChat();
    else if (!await openIfThere(id, true) && conversation === id) newChat();
    await refreshChats();
    await refreshSpeed();
  },
  queue(event) { showQueue(event.items); },
  undone(event) { markUndone(event.changes); },
  silence() { silence(); },
  notice(event) { if (event.all) notice(said(event.text)); },  // Others are only for the computer
  do(event) { app?.act(JSON.stringify(event)); },
  approval(event) {
    showApproval(event);
    openWindow();
  },
  approval_done(event) { document.querySelector(`[data-approval="${event.id}"]`)?.remove(); },
  async user(event) {
    busy = true;
    running = event.conversation;
    lastRequest = {text: event.text, files: event.files.map(file => file.id)};
    filesWereSent(event.files);
    startedAt = Date.now();
    onPhone = Boolean(event.on_phone);
    // A new chat on the computer stays there, and a message that waited has its own chat
    if (conversation === null && event.from_phone && !event.queued) {
      opening++;
      conversation = event.conversation;
      localStorage.setItem('chat', conversation);
      $('messages').replaceChildren();
    }
    await refreshChats();
  },
  idle() {
    if (onPhone) openWindow();  // It made room while the phone was used
    busy = false;
    running = null;
    finishWork('Ended');
    showChats();
  },
  speed(event) { $('speed').value = event.effort; },
};

// The app and its small window are two pages, and either may have asked.
function openWindow() {
  if (popup && localStorage.getItem('asked') === String(running)) app.open();
}

function receive(event) {
  const work = handlers[event.type]?.(event);
  work?.catch?.(error => notice(error.message));
  if (event.conversation !== undefined && event.conversation === conversation) {
    if (event.type !== 'partial') missed = true;
    showPartial(event.type === 'partial' ? event.text : '');
    if (['user', 'progress', 'reply', 'error', 'file', 'changes'].includes(event.type)) show(event);
    if (event.type === 'tool_start') addStep(event);
    if (event.type === 'tool_end') {
      const step = [...document.querySelectorAll('.step.running')].find(item => item.dataset.call === event.id);
      if (step) finishStep(step, event);
    }
    if (event.type === 'user') expectAnswer();
    if (askedHere.has(event.conversation) && (speakReplies || spoken)) readAnswer(event);
    if (event.type === 'reply') answer = said(event.text);
    if (event.type === 'idle') afterAnswer();
  }
  updateStatus(event.type === 'thinking' ? t('Thinking…') : '');
}

async function ask(text, files = [], note = '', heard = {}) {
  stopSpeaking();
  if (!busy) $('dots').hidden = false;
  const chat = conversation;
  try {
    const sent = await getJson('POST', 'chat', {text, conversation, note, files, heard, on: target});
    askedHere.add(sent.conversation);
    localStorage.setItem('asked', sent.conversation);
    filesWereSent(files.map(id => ({id})));
    // A message that waits has no event yet, and one to a deleted chat gets a new chat
    if (conversation === chat && (chat === null ? sent.queued : chat !== sent.conversation)) {
      await refreshChats();
      await openChat(sent.conversation);
    }
  } catch (error) {
    showDots();
    throw error;
  }
}

const sendMessage = withSpinner($('send'), async () => {
  const text = $('input').value.trim();
  if (!(text || attached.length)) return;
  if (isCopying()) throw new Error(t('Wait until the files are copied.'));
  // What the speech service also heard goes along, unless the words were edited
  const note = heard?.text === text ? heard.note : '';
  spoken = false;
  await ask(text, attached.map(file => file.id), note);
  heard = null;
  $('input').value = '';
  $('input').oninput();
});
// The phone saves a file from an address that works for a short time.
const fileAction = {
  label: 'Save', sign: 'save',
  async run(file) {
    const {link} = await getJson('POST', `files/${file.id}/link`);
    const save = make('a');
    save.href = link;
    save.download = file.name;
    document.body.append(save);
    save.click();
    save.remove();
  },
};
prepareAttaching();
prepareSearch(showChats);
$('composer').onsubmit = event => {
  event.preventDefault();
  sendMessage();
};
$('input').oninput = () => {
  $('input').style.height = '';
  $('input').style.height = $('input').scrollHeight + 'px';
  showSend();
};
$('stop').onclick = attempt(async () => {
  silence();
  if (!busy) return;
  $('stop').classList.add('loading');  // Until the task has ended
  try {
    await api('POST', 'stop');
  } catch (error) {
    $('stop').classList.remove('loading');
    throw error;
  }
});

// Voice

let answer = '';  // The last one, for the small window
const loadSpeech = text => api('POST', 'speak', {text, language}).then(response => response.blob());
function showSpeakReplies() { $('speak-replies').setAttribute('aria-checked', speakReplies); }
$('speak-replies').onclick = () => {
  speakReplies = !speakReplies;
  localStorage.setItem('speak', speakReplies ? 'yes' : 'no');
  if (!speakReplies) stopSpeaking();
  showSpeakReplies();
};

const RATE = 16000;
const MAX_SECONDS = 60;
let recorder = null;
let holding = false;
let starting = false;
let heard = null;
let writing = false;  // While the speech becomes text

function wavFile(chunks) {
  const length = chunks.reduce((sum, chunk) => sum + chunk.length, 0);
  const view = new DataView(new ArrayBuffer(44 + length * 2));
  const word = (at, text) => [...text].forEach((letter, i) => view.setUint8(at + i, letter.charCodeAt(0)));
  word(0, 'RIFF'); view.setUint32(4, 36 + length * 2, true); word(8, 'WAVEfmt ');
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, RATE, true); view.setUint32(28, RATE * 2, true);
  view.setUint16(32, 2, true); view.setUint16(34, 16, true);
  word(36, 'data'); view.setUint32(40, length * 2, true);
  let at = 44;
  for (const chunk of chunks)
    for (const value of chunk) {
      view.setInt16(at, Math.max(-1, Math.min(1, value)) * 32767, true);
      at += 2;
    }
  return new Blob([view], {type: 'audio/wav'});
}

async function startRecording() {
  stopSpeaking();
  if (!navigator.mediaDevices) throw new Error(t('This phone does not allow the microphone here.'));
  const stream = await navigator.mediaDevices.getUserMedia({audio: {echoCancellation: true, noiseSuppression: true}})
    .catch(() => { throw new Error(t('Allow the microphone in the phone’s settings.')); });
  const stop = () => stream.getTracks().forEach(track => track.stop());
  if (!holding) {  // Let go before the microphone was ready
    stop();
    notice(t('Hold the button while you speak.'));
    return;
  }
  const context = new AudioContext({sampleRate: RATE});
  const source = context.createMediaStreamSource(stream);
  const node = context.createScriptProcessor(4096, 1, 1);
  const chunks = [];
  const current = recorder = {chunks, close() { stop(); context.close(); }};
  node.onaudioprocess = event => {
    if (recorder !== current) return;
    chunks.push(event.inputBuffer.getChannelData(0).slice());
    if (chunks.length * 4096 / RATE > MAX_SECONDS) attempt(finishRecording)();
  };
  source.connect(node);
  node.connect(context.destination);
  navigator.vibrate?.(30);
  updateStatus(t('Listening… release when done'));
}

// The words go into the message box. Nothing is sent until Send is pressed.
async function finishRecording() {
  const current = recorder;
  if (!current || current.ending) return;
  current.ending = true;
  await new Promise(resolve => setTimeout(resolve, 300));  // The last word
  recorder = null;
  current.close();
  if (current.chunks.length * 4096 / RATE < 0.6) {
    updateStatus();
    notice(t('Hold the button while you speak.'));
    return;
  }
  writing = true;
  updateStatus(t('Understanding your speech…'));
  $('input').placeholder = t('Writing what you said…');
  try {
    const {text, note} = await getJson('POST', 'voice', wavFile(current.chunks));
    $('input').value = [$('input').value.trim(), text].filter(Boolean).join(' ');
    heard = {text: $('input').value, note};
    $('input').oninput();
  } finally {
    writing = false;
    showTarget();
    updateStatus();
  }
}

async function press() {
  if (about.speech) { toggleListening(); return; }  // The app hears and writes at the same time
  if (holding || starting || recorder || writing || busy) return;
  holding = starting = true;
  try {
    await startRecording();
  } finally {
    starting = false;
  }
}
function release() {
  holding = false;
  attempt(finishRecording)();
}
$('mic').onpointerdown = attempt(async event => {
  event.preventDefault();
  $('mic').setPointerCapture(event.pointerId);
  await press();
});
$('mic').onpointerup = $('mic').onpointercancel = $('mic').onlostpointercapture = release;
$('mic').onkeydown = attempt(async event => {
  if (!event.repeat && [' ', 'Enter'].includes(event.key)) await press();
});
$('mic').onkeyup = release;
$('mic').oncontextmenu = event => event.preventDefault();

// Screen

let monitor = 1;
let known = '';
let watching = false;

function showLoader(text) {
  $('loader').hidden = !text;
  $('loader').lastElementChild.textContent = text;
}

async function watchScreen() {
  if (watching) return;
  watching = true;
  let failures = 0;
  try {
    while (!$('screen').hidden && !document.hidden && token) {
      try {
        const response = await api('GET', `screen?monitor=${monitor}&known=${known}`);
        known = response.headers.get('X-Screen');
        document.querySelector('[data-monitor]').hidden = Number(response.headers.get('X-Monitors')) < 2;
        if (response.status === 200) {
          const old = $('picture').src;
          $('picture').src = URL.createObjectURL(await response.blob());
          if (old) URL.revokeObjectURL(old);
        } else {
          showLoader('');  // The picture is still right
        }
        failures = 0;
        await new Promise(resolve => setTimeout(resolve, 350));
      } catch (error) {
        // One lost picture is normal on a mobile network
        if (++failures > 1) {
          notice(error.message);
          showLoader(t('Trying again…'));
        }
        await new Promise(resolve => setTimeout(resolve, failures > 1 ? 3000 : 500));
      }
    }
  } finally {
    watching = false;
  }
}

const send = body => api('POST', 'input', {monitor, ...body});
const clamp = (value, low, high) => Math.max(low, Math.min(high, value));

const DRAG_ZOOM = 2.5;  // How close the view gets while the pointer moves or scrolls
const MAX_ZOOM = 8;
const at = {x: 0.5, y: 0.5};  // Where on the computer's screen the pointer is
const look = {x: 0.5, y: 0.5};  // Which part of the screen is in the middle of the view
let zoom = 1;  // Chosen with two fingers
let shown = 1;  // What is visible now, on its way to the chosen zoom or the drag zoom
let dragging = false;  // While the pointer moves or scrolls
const goal = () => dragging ? Math.max(zoom, DRAG_ZOOM) : zoom;

function pictureSize(scale) {
  const picture = $('picture');
  const view = $('view');
  if (!picture.naturalWidth || !view.clientWidth) return null;
  const fit = Math.min(view.clientWidth / picture.naturalWidth, view.clientHeight / picture.naturalHeight);
  return {x: picture.naturalWidth * fit * scale, y: picture.naturalHeight * fit * scale};
}

function layout() {
  const size = pictureSize(shown);
  if (!size) return;
  const view = {x: $('view').clientWidth, y: $('view').clientHeight};
  const corner = {};
  for (const axis of ['x', 'y']) {
    const half = view[axis] / 2 / size[axis];
    // The view follows a moving pointer before it reaches the edge
    if (dragging) look[axis] = clamp(look[axis], at[axis] - half / 2, at[axis] + half / 2);
    look[axis] = half >= 0.5 ? 0.5 : clamp(look[axis], half, 1 - half);
    corner[axis] = view[axis] / 2 - look[axis] * size[axis];
  }
  $('picture').style.width = size.x + 'px';
  $('picture').style.height = size.y + 'px';
  $('picture').style.transform = `translate(${corner.x}px, ${corner.y}px)`;
  $('pointer').style.transform = `translate(${corner.x + at.x * size.x}px, ${corner.y + at.y * size.y}px)`;
}
$('picture').onload = () => {
  $('picture').hidden = false;
  showLoader('');
  layout();
};
new ResizeObserver(layout).observe($('view'));

// Change the zoom while one point of the screen stays where it is in the view
function zoomAround(point, next) {
  for (const axis of ['x', 'y']) look[axis] = point[axis] + (look[axis] - point[axis]) * shown / next;
  shown = next;
  layout();
}

const calm = matchMedia('(prefers-reduced-motion: reduce)');
let frame = null;
function animate() {
  frame ??= requestAnimationFrame(() => {
    frame = null;
    const end = goal();
    const near = calm.matches || Math.abs(end - shown) < 0.01;
    zoomAround(at, near ? end : shown + (end - shown) * 0.2);
    if (!near) animate();
  });
}

// One move at a time, always to the newest place, so that moves cannot arrive in the wrong order
let pointing = null;
let unsent = false;
let move = {kind: 'move'};
async function sendMove() {
  try {
    await send({...move, ...at});
  } catch (error) {
    if (error.status !== 422 || move.kind !== 'move') throw error;
    // An OpenFall that was not restarted after an update moves the pointer only to scroll
    move = {kind: 'scroll', notches: 0};
    await send({...move, ...at});
  }
}
function movePointer() {
  unsent = true;
  pointing ??= attempt(async () => {
    try {
      while (unsent) {
        unsent = false;
        await sendMove();
      }
    } finally {
      pointing = null;
    }
  })();
}
async function useMouse(body) {
  const place = {...at};
  await pointing;
  await send({...body, ...place});
}

// Scrolling collects until it makes a whole notch. A positive number scrolls up.
let rolling = null;
let owed = 0;
function scrollBy(notches) {
  if (owed * notches < 0) owed = 0;  // The other way starts at once
  owed += notches;
  if (Math.abs(owed) < 1) return;
  rolling ??= attempt(async () => {
    try {
      while (Math.abs(owed) >= 1) {
        const whole = clamp(Math.trunc(owed), -20, 20);
        owed -= whole;
        await useMouse({kind: 'scroll', notches: whole});
      }
    } finally {
      rolling = null;
      owed %= 1;
    }
  })();
}

// Two fingers that go the same way scroll, and otherwise they pinch
function gestureOf([a, b]) {
  const [one, two] = [a, b].map(finger => ({x: finger.x - finger.from.x, y: finger.y - finger.from.y}));
  const ways = [Math.hypot(one.x, one.y), Math.hypot(two.x, two.y)];
  if (Math.min(...ways) >= 5) return one.x * two.x + one.y * two.y > 0 ? 'scroll' : 'pinch';
  return Math.max(...ways) >= 30 ? 'pinch' : null;  // One finger rests
}

// Fingers on an area: one drags or taps, and two pinch or scroll
function followFingers(area, {drag, pinch, scroll, tap, end}) {
  const fingers = new Map();
  let moved = false;
  let gesture = null;
  let several = false;
  const pair = () => {
    const [a, b] = [...fingers.values()];
    return {x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, spread: Math.hypot(a.x - b.x, a.y - b.y)};
  };
  area.onpointerdown = event => {
    event.preventDefault();
    area.setPointerCapture(event.pointerId);
    fingers.set(event.pointerId, {x: event.clientX, y: event.clientY, time: event.timeStamp});
    for (const finger of fingers.values()) finger.from = {x: finger.x, y: finger.y};
    several = moved = fingers.size > 1;
    gesture = scroll ? null : 'pinch';
  };
  area.onpointermove = event => {
    const finger = fingers.get(event.pointerId);
    if (!finger) return;
    const now = {x: event.clientX, y: event.clientY, time: event.timeStamp};
    if (several) {
      const before = fingers.size === 2 && pair();
      Object.assign(finger, now);
      if (!before) return;
      gesture ??= gestureOf([...fingers.values()]);
      if (gesture === 'scroll') scroll(pair().y - before.y);
      if (gesture === 'pinch' && before.spread) pinch(before, pair());
      return;
    }
    // A finger is never quite still, so a short way is still a tap
    if (!moved && Math.hypot(now.x - finger.from.x, now.y - finger.from.y) < 12) return;
    moved = true;
    drag(now.x - finger.x, now.y - finger.y, now.time - finger.time, finger.from.x);
    Object.assign(finger, now);
  };
  area.onpointerup = area.onpointercancel = event => {
    if (!fingers.delete(event.pointerId) || fingers.size) return;
    end?.();
    if (!moved && event.type === 'pointerup') tap(event);
  };
  area.oncontextmenu = event => event.preventDefault();
  area.onwheel = event => {  // From a computer's mouse
    event.preventDefault();
    scrollBy(-event.deltaY / (event.deltaMode ? 3 : 100));
  };
}

// Where a place on the phone is on the computer's screen
function placeOnScreen(x, y) {
  const box = $('picture').getBoundingClientRect();
  return {x: (x - box.left) / box.width, y: (y - box.top) / box.height};
}
function pinchTo(point, before, after) {
  dragging = false;
  zoom = clamp(shown * after.spread / before.spread, 1, MAX_ZOOM);
  zoomAround(point, zoom);
}
function lookAround(dx, dy) {
  const size = pictureSize(shown);
  if (!size) return;
  look.x -= dx / size.x;
  look.y -= dy / size.y;
  layout();
}

// The touchpad moves the pointer. The view comes closer until the finger is lifted.
// A tap on its left side is the left mouse button, and on its right side the right one.
// The strip at its right edge is the mouse wheel: pulling it down scrolls down.
const NOTCH = 24;  // How far a finger goes for one notch of the wheel
const onStrip = x => x >= $('strip').getBoundingClientRect().left;
let rest = null;
function comeCloser() {
  clearTimeout(rest);
  dragging = true;
  animate();
}
let firstTap = null;
followFingers($('touchpad'), {
  drag(dx, dy, time, from) {
    comeCloser();
    if (onStrip(from)) { scrollBy(-dy / NOTCH); return; }
    const size = pictureSize(goal());
    if (!size) return;
    // A slow finger is exact and a fast one crosses the screen
    const speed = 1 + Math.min(Math.hypot(dx, dy) / Math.max(time, 1) * 1.5, 3);
    at.x = clamp(at.x + dx * speed / size.x, 0, 1);
    at.y = clamp(at.y + dy * speed / size.y, 0, 1);
    layout();
    movePointer();
  },
  pinch(before, after) { pinchTo(at, before, after); },
  scroll(way) {
    comeCloser();
    scrollBy(way / NOTCH);
  },
  end() {
    clearTimeout(rest);
    // A short wait, because a long way takes several strokes
    rest = setTimeout(() => { dragging = false; animate(); }, 500);
  },
  tap(event) {
    if (onStrip(event.clientX)) return;
    const second = firstTap !== null;
    clearTimeout(firstTap);
    firstTap = null;
    navigator.vibrate?.(15);
    const middle = ($('touchpad').getBoundingClientRect().left + $('strip').getBoundingClientRect().left) / 2;
    if (event.clientX > middle) {
      attempt(() => useMouse({kind: 'right'}))();
      return;
    }
    if (second) {
      attempt(() => useMouse({kind: 'double'}))();
      return;
    }
    firstTap = setTimeout(attempt(async () => {
      firstTap = null;
      await useMouse({kind: 'click'});
    }), 260);
  },
});

// The picture itself never clicks: it zooms, slides, and brings the pointer to a tap.
followFingers($('view'), {
  drag: lookAround,
  pinch(before, after) {
    if ($('picture').hidden) return;
    pinchTo(placeOnScreen(before.x, before.y), before, after);
    lookAround(after.x - before.x, after.y - before.y);
  },
  tap(event) {
    if (isTyping()) { stopTyping(); return; }
    const {x, y} = placeOnScreen(event.clientX, event.clientY);
    if (!(x >= 0 && x <= 1 && y >= 0 && y <= 1)) return;
    Object.assign(at, {x, y});
    layout();
    movePointer();
  },
});

$('mouse').onclick = attempt(async event => {
  const button = event.target.closest('button');
  if (!button) return;
  const {keys, monitor: next} = button.dataset;
  if (keys) {
    navigator.vibrate?.(15);
    await send({kind: 'keys', text: keys});
  }
  if (next !== undefined) {
    showLoader(t('Loading the next screen…'));
    const response = await api('GET', 'screen?monitor=' + monitor + '&known=' + known);
    monitor = monitor % Number(response.headers.get('X-Monitors')) + 1;
    known = '';
    at.x = at.y = 0.5;
  }
});

// The arrow puts the text where the computer is typing now
const showArrow = () => {
  $('type').hidden = !$('type-text').value;
  followText($('type-text'));
};
$('type-text').oninput = showArrow;
$('type').onmousedown = event => event.preventDefault();  // The phone's keyboard stays open

// The touchpad makes room for the keyboard. It comes back with the mouse button, with a tap
// on the picture, and when the keyboard is closed, which leaves the cursor in the box.
const isTyping = () => document.activeElement === $('type-text');
const stopTyping = () => $('type-text').blur();
$('to-mouse').onclick = stopTyping;
let lowest = 0;
$('type-text').onfocus = () => { lowest = innerHeight; };
addEventListener('resize', () => {
  lowest = Math.min(lowest, innerHeight);
  if (isTyping() && innerHeight - lowest > 120) stopTyping();
});
const typeText = withSpinner($('type'), async () => {
  const text = $('type-text').value;
  if (!text) return;
  await send({kind: 'text', text});
  $('type-text').value = $('type-text').value.slice(text.length);  // More was typed meanwhile
  showArrow();
});
$('typing').onsubmit = event => {
  event.preventDefault();
  typeText();
};

function showPart(screen) {
  $('screen').hidden = !screen;
  $('chat').hidden = screen;
  $('show-screen').setAttribute('aria-pressed', screen);
  $('show-chat').setAttribute('aria-pressed', !screen);
  document.querySelector('header .new-chat').hidden = screen;
  showChats();
  if (screen) watchScreen();
}
$('show-chat').onclick = () => showPart(false);
$('show-screen').onclick = () => showPart(true);

// The app and its small window are two pages. What is chosen in one also counts in the other.
window.addEventListener('storage', ({key, newValue}) => {
  if (key === 'speak') {
    speakReplies = newValue === 'yes';
    if (!speakReplies) stopSpeaking();
    showSpeakReplies();
  }
  if (key === 'language') language = newValue ?? '';
  if (key === 'interface') location.reload();
  if (key === 'target') {
    target = newValue === 'phone' && about.can_control && about.control ? 'phone' : 'computer';
    showTarget();
  }
});

// Without an answer, the code may still be good. It is kept in case the app is closed meanwhile.
async function pairWithCode() {
  localStorage.setItem('code', code);
  let response;
  do {
    response = await fetch('/api/pair', {
      method: 'POST', headers: {'Content-Type': 'application/json', 'X-OpenFall-Token': token}, body: JSON.stringify({code}),
    }).catch(() => null);
    if (response?.status < 500) break;
    await new Promise(resolve => setTimeout(resolve, 2000));
  } while (true);
  const data = await response.json().catch(() => ({}));
  code = '';
  localStorage.removeItem('code');
  if (response.ok) {
    token = data.token;
    find = data.find;
    localStorage.setItem('token', token);
    localStorage.setItem('find', JSON.stringify(find));
  } else if (!token) {
    askToPair(data.detail);
  }
}

attempt(async () => {
  const [linked, ...choices] = location.hash.slice(1).split('&');
  code = linked || localStorage.getItem('code') || '';
  history.replaceState(null, '', '/');
  keepChoices(choices);
  speakReplies = localStorage.getItem('speak') === 'yes';
  language = localStorage.getItem('language') ?? '';
  await loadInterface(localStorage.getItem('interface')).finally(() => document.body.classList.remove('loading'));
  $('interface').replaceChildren(new Option(t('Phone’s language'), ''),
    ...Object.entries(INTERFACES).map(([name, label]) => new Option(label, name)));
  $('interface').value = localStorage.getItem('interface') ?? '';
  prepareAssistant();
  showSpeakReplies();
  newChat();
  updateStatus();
  if (code) {
    expectComputer();
    await pairWithCode();
  } else if (!token) {
    askToPair();
  }
  if (token) tellApp();
  if (token) navigator.serviceWorker?.register('/worker.js').catch(() => {});  // Opens this page later, too
  expectComputer();
  connect();
})();
