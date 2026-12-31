'use strict';

// The small hands-free window, where the browser makes it and not the app
let ownWindow = null;
const $ = id => document.getElementById(id) ?? ownWindow?.document.getElementById(id);
let token = sessionStorage.getItem('token') || '';

let state = null;
let engine = null;  // The AI that was found, or what is missing
let conversation = null;
let busy = false;
let recording = 'off';
let running = null;  // The chat whose task is running
shownSource = 'computer';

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
    throw new Error(typeof data.detail === 'string' ? said(data.detail) : t('Check the values and try again.'));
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
  const text = item.type === 'user' ? '' : said(item.text);
  if (item.type === 'user') { append(userMessage(item)); return; }
  if (item.type === 'file') { append(sentFile(item)); return; }
  if (item.type === 'changes') { append(changesCard(item)); return; }
  const message = make('div', 'message ' + item.type);
  addFormatted(message, text);
  if (item.type === 'reply') {
    const read = make('button', 'read quiet', t('Read aloud'));
    read.onclick = attempt(() => speak(text));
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
  card.append(make('p', '', said(engine.problem)));
  const actions = make('div', 'actions');
  const add = (label, action, primary) => {
    const button = make('button', primary ? 'primary' : '', label);
    button.onclick = attempt(action);
    actions.append(button);
  };
  if (engine.claude_code) add(t('Sign in to Claude Code'), () => api('POST', 'setup', {action: 'login'}), true);
  else add(t('Install Claude Code'), () => api('POST', 'setup', {action: 'install'}), true);
  // Claude comes first. This is for people who do not have it.
  add(t('Connect free AI'), connectFree);
  add(t('Use an API key'), openSettings);
  add(t('Check again'), findEngine);
  card.append(actions, make('p', 'engine', t(FREE_NOTE)));
  return card;
}

const FREE_NOTE = 'The free AI uses your own free OpenRouter account and has a daily limit. ' +
  'Your messages and screenshots go to free AI services, which may keep them and train on them.';
async function connectFree() {
  await api('POST', 'free/connect');
  notice(t('Sign in and agree in your browser, then come back here.'));
}

// How many requests the free AI still allows today.
async function showFreeLeft() {
  const box = $('free-left');
  if (engine?.provider !== 'free') { box.hidden = true; return; }
  const today = await getJson('GET', 'free').catch(() => null);
  box.hidden = !today || engine?.provider !== 'free';
  if (today) box.textContent = t('{left} of {limit} free requests left today', today);
}

function showWelcome() {
  work = null;
  const box = make('div', 'welcome');
  const mark = make('img', 'mark');
  mark.src = '/web/icon.png';
  mark.alt = '';
  box.append(mark, make('h1', '', t('What should your computer do?')));
  if (!engine) {
    box.append(make('p', '', t('Looking for an AI on this computer…')));
  } else if (!engine.ready) {
    box.append(setupCard());
  } else {
    box.append(make('p', '', t('Type, speak or drop a file here, in any language.')));
    box.append(make('p', 'engine', t('Using {name}', {name: said(engine.label) + (engine.model ? ': ' + engine.model : '')})));
    const examples = make('div', 'examples');
    for (const [sign, text] of EXAMPLES) {
      const button = make('button');
      button.append(icon(sign), make('span', '', t(text)));
      button.onclick = attempt(() => ask(t(text)));
      examples.append(button);
    }
    box.append(examples, make('p', 'downloads'));
  }
  if (state.limits) box.append(make('p', 'engine', said(state.limits)));
  $('messages').replaceChildren(box);
  showDownloads();
}

// How often OpenFall was downloaded, according to GitHub. It counts up the first time.
let downloads = null;
let counted = false;
function showDownloads() {
  const line = document.querySelector('.downloads');
  if (!line || !downloads) return;
  const write = count => { line.textContent = t('{count} downloads so far', {count: count.toLocaleString(locale)}); };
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
  const chats = found ?? state.conversations.filter(chat => chat.source === shownSource);
  $('sources').hidden = Boolean(found);
  $('sources').replaceChildren(sourceTabs(state.conversations, renderChats));
  $('chats').replaceChildren(...chats.map(chat => {
    const row = make('div', 'chat' + (chat.id === conversation ? ' active' : ''));
    const open = ownDirection(make('button', '', chat.title));
    open.title = chat.title;
    if (chat.found) open.append(make('small', '', chat.found));
    open.onclick = attempt(() => openChat(chat.id));
    const remove = make('button');
    remove.append(icon('close'));
    remove.setAttribute('aria-label', t('Delete chat: {name}', {name: chat.title}));
    remove.onclick = attempt(async () => {
      if (!confirm(t('Delete this chat permanently?'))) return;
      await api('DELETE', 'conversations/' + chat.id);
      if (chat.id === conversation) newChat();
      await refresh();
    });
    row.append(open, remove);
    if (chat.id === running) open.append(make('i', 'dot'));
    return row;
  }));
  if (!chats.length) $('chats').append(make('p', 'none', found ? t('Nothing found.') : shownSource === 'phone'
    ? t('Chats that you start on a phone will be here.') : t('Your chats will be here.')));
}

async function refresh() {
  state = await getJson('GET', 'state');
  await lookAgain();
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
  showMatch();
  renderChats();
  document.body.classList.remove('show-chats');
}

// Voice

const loadSpeech = (text, voice) => api('POST', 'speak', {text, voice}).then(response => response.blob());

let answers = 0;
async function afterAnswer() {
  const number = ++answers;
  const finished = await endSpeech();
  if (busy || !finished || number !== answers) return;
  if ($('hands-free').checked) await listen('start');
  else await fallAsleep(!state.settings.speak_replies);
}

// "Hey OpenFall" opens the small window, unless the user is looking at this one. After the
// answer everything is as before.
let woken = false;
async function wakeUp() {
  if (!document.hasFocus() && !flyout) {
    woken = true;
    await setFlyout(true);
  }
  await listen('start');
}
async function fallAsleep(showReply) {
  if (!woken) return;
  woken = false;
  await setFlyout(false);
  if (showReply && (state.can_float || state.can_pin)) await api('POST', 'show');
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
  canvas.setAttribute('aria-label', t('QR code to connect a phone'));
  const pen = canvas.getContext('2d');
  pen.fillStyle = '#fff';
  pen.fillRect(0, 0, canvas.width, canvas.height);
  pen.fillStyle = '#000';
  rows.forEach((row, y) => [...row].forEach((on, x) => {
    if (on === '1') pen.fillRect((x + margin) * dot, (y + margin) * dot, dot, dot);
  }));
  return canvas;
}

function renderPhone(box, phone) {
  const words = make('div');
  words.append(make('strong', '', phone.connected ? t('Phone connected') : t('Control this computer from your phone')));
  words.append(make('p', '', said(phone.problem) || (phone.qr.length
    ? t('Scan this with the camera of an iPhone or Android phone, or with the OpenFall app. Or open the link in a browser on any computer. Each code connects one device, on any network.') + ' ' +
      (phone.can_remember ? '' : t('This computer has no password store, so devices have to scan again when OpenFall was restarted.'))
    : phone.tailscale.on ? t('Connecting…') : t('Preparing the QR code. This can take ten minutes.'))));
  const actions = make('div', 'actions');
  const add = (label, action) => {
    const button = make('button', '', label);
    button.type = 'button';
    button.onclick = attempt(() => action(button));
    actions.append(button);
  };
  if (phone.link) add(t('Copy link'), async button => {
    await navigator.clipboard.writeText(phone.link);
    button.textContent = t('Copied');
  });
  if (!phone.tailscale.on && !phone.qr.length) add(t('Skip the wait with Tailscale (free)'), openTailscale);
  words.append(actions);
  box.replaceChildren(phone.qr.length ? drawCode(phone.qr) : make('i', 'spinner'), words);
  showDevices($('phone-devices'), phone.devices);
}

// Devices that may connect. Removing one works at once, also while it is connected.
let deviceProblem = '';
function showDevices(list, devices) {
  const row = (label, details, action, path) => {
    const item = make('li');
    const words = make('span', '', label);
    if (details) words.append(make('small', '', details));
    const remove = make('button', 'danger', action);
    remove.type = 'button';
    remove.onclick = async () => {
      deviceProblem = '';
      await api('DELETE', 'phone/devices' + path).catch(error => { deviceProblem = error.message; });
      attempt(async () => showDevices(list, (await getJson('GET', 'phone')).devices))();
    };
    item.append(words, remove);
    return item;
  };
  const day = time => new Date(time).toLocaleString(locale, {dateStyle: 'medium', timeStyle: 'short'});
  list.replaceChildren(...devices.map(device => row(device.name,
    `${device.connected ? t('Connected now.') : t('Last connected {date}.', {date: day(device.seen)})} ${t('Added {date}.', {date: day(device.added)})}`,
    t('Remove'), '/' + device.id)));
  if (devices.length > 1) list.append(row('', '', t('Remove all'), ''));
  if (deviceProblem) list.append(make('li', 'problem', deviceProblem));
  if (list.id === 'devices' && !devices.length) list.append(make('li', '', t('No devices yet.')));
}

async function openPhone() {
  if ($('phone').open) return;
  await api('POST', 'phone/start');
  await renderAccess();
  $('phone').showModal();
}
$('open-phone').onclick = attempt(openPhone);
$('close-phone').onclick = () => $('phone').close();

// Tailscale gives this computer an address that stays the same

let access = null;  // How phones and AI apps reach this computer now
async function renderAccess() {
  const phone = await getJson('GET', 'phone');
  const {on, address, joining, step, page} = phone.tailscale;
  if (access && on && !access.tailscale.on) {  // It turned on remote access, too
    state.settings.phone_access = form.phone_access.checked = true;
    $('tailscale').close();
    notice(t('Tailscale is connected.'));
  }
  access = phone;
  renderPhone($('phone-details'), phone);
  if ($('settings').open) showSavedAccess();

  $('tailscale-step').hidden = !joining;
  $('tailscale-step').lastElementChild.textContent = said(step) || t('Connecting…');
  $('tailscale-connect').textContent = joining ? t('Open the page') : t('Connect Tailscale');
  $('tailscale-connect').hidden = joining && !page;
  $('tailscale-later').textContent = joining ? t('Cancel') : t('Not now');

  $('connection').hidden = !joining && (!phone.on || Boolean(phone.link));
  $('connection-text').textContent = said(joining ? step : phone.problem)
    || (joining || on ? t('Connecting…') : t('Connecting your phone. This can take ten minutes.'));
  $('connection-action').textContent = joining || on ? t('Open the page') : t('Skip the wait with Tailscale (free)');
  $('connection-action').hidden = (joining || on) && !page;
}
function openTailscale() {
  $('tailscale-problem').textContent = '';
  if (!$('tailscale').open) $('tailscale').showModal();
}
const tailscaleAttempt = method => async () => {
  $('tailscale-problem').textContent = '';
  try {
    await api(method, 'tailscale');
    await renderAccess();
    return true;
  } catch (error) { $('tailscale-problem').textContent = error.message; }
};
const connectTailscale = tailscaleAttempt('POST');
const leaveTailscale = tailscaleAttempt('DELETE');
$('tailscale-connect').onclick = connectTailscale;
$('tailscale-later').onclick = async () => { if (await leaveTailscale()) $('tailscale').close(); };
$('connection-action').onclick = () => access.tailscale.on || access.tailscale.joining ? connectTailscale() : openTailscale();

// AI apps on the web, which use this computer through a private link

const APP_STEPS = {
  claude: 'Link copied. In Claude, add a custom connector, paste the link and choose “No sign-in”.',
  chatgpt: 'Link copied. In ChatGPT, add a custom MCP server, paste the link and choose “No authentication”.',
  gemini: 'Link copied. In Gemini, paste it under “Custom apps”. Outside the US, use Gemini CLI.',
};
const appLinks = {};  // Only here, and only until the app has used it
const appAttempt = action => async event => {
  $('apps-problem').textContent = '';
  try { await action(event.target); await renderAccess(); } catch (error) { $('apps-problem').textContent = error.message; }
};
async function copyFrom(button, text) {
  await navigator.clipboard.writeText(text);
  button.textContent = t('Copied');
  await new Promise(resolve => setTimeout(resolve, 1000));
}

function showSavedAccess() {
  const {tailscale: {on, address, joining}, problem, apps, devices} = access;
  const row = (name, details, kind, buttons) => {
    const item = make('li');
    const words = make('span', '', name);
    if (details) words.append(make('small', kind, details));
    item.append(words, ...buttons.map(([label, action, isDanger, isOff]) => {
      const button = make('button', isDanger ? 'danger' : '', label);
      button.type = 'button';
      button.disabled = Boolean(isOff);
      button.setAttribute('aria-label', `${label}: ${name}`);
      button.onclick = appAttempt(action);
      return button;
    }));
    return item;
  };
  $('tailscale-row').replaceChildren(row('Tailscale',
    address || (on || joining ? said(problem) || t('Connecting…') : t('Free. Your phone connects without waiting.')), address ? 'done' : '',
    [on ? [t('Disconnect'), () => api('DELETE', 'tailscale'), true] : [t('Connect'), openTailscale]]));
  $('apps-note').hidden = Boolean(address);
  $('apps').replaceChildren(...apps.map(({id, label, status}) => {
    const link = status === 'waiting' && appLinks[id];
    const end = [status === 'connected' ? t('Disconnect') : t('Cancel'), () => api('DELETE', 'apps/' + id), true, !address];
    const connect = [t('Connect'), async button => {
      appLinks[id] = (await getJson('POST', 'apps/' + id)).link;
      await copyFrom(button, appLinks[id]).catch(() => {});  // There is a button for it as well
      await api('POST', `apps/${id}/open`);
    }, false, !address];
    const copy = [[t('Copy link'), button => copyFrom(button, link)]];
    if (id === 'gemini') copy.push([t('Copy for Gemini CLI'),
      button => copyFrom(button, `gemini mcp add --scope user --transport http openfall ${link}`)]);
    return row(label, status === 'connected' ? t('Connected') : link ? t(APP_STEPS[id]) : '', status === 'connected' ? 'done' : '',
      status === 'connected' ? [end] : link ? [...copy, end] : [connect]);
  }));
  showDevices($('devices'), devices);
}

// Keep the window above other apps

function showPin() {
  const on = state.settings.keep_on_top;
  $('pin').setAttribute('aria-pressed', on);
  $('pin').title = on ? t('Stop keeping on top') : t('Keep on top of other windows');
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
  if (on === flyout) return;
  if (on) $('settings').close();
  if (!state.can_float) {
    if (on) await floatPage();
    else ownWindow.close();
    return;
  }
  flyout = (await getJson('POST', 'flyout', {on})).on;  // Not in full screen on a Mac
  document.body.classList.toggle('mini', flyout);
  $('flyout').hidden = !flyout;
  if (!flyout) $('messages').scrollTop = $('messages').scrollHeight;
}

// Browsers such as Chrome and Edge can show a part of a page above other apps. They allow it
// only after a click. So after "Hey OpenFall" the page itself listens, which works too.
async function floatPage() {
  const small = await window.documentPictureInPicture?.requestWindow({width: 380, height: 84})
    .catch(error => { if (error.name !== 'NotAllowedError') throw error; });
  if (!small) return;
  const {document: page} = small;
  for (const name of ['lang', 'dir']) page.documentElement[name] = document.documentElement[name];
  page.title = document.title;
  page.head.append(...[...document.querySelectorAll('link[rel=stylesheet]')].map(link => link.cloneNode()));
  page.body.className = 'mini';
  const box = $('flyout');
  const icons = document.querySelector('body > svg');
  page.body.append(icons.cloneNode(true), box);
  ownWindow = small;
  flyout = true;
  box.hidden = false;
  updateStatus();
  small.addEventListener('pagehide', () => {
    document.body.append(box);
    ownWindow = null;
    flyout = false;
    box.hidden = true;
    // Closed by the user, who may not see the page. The microphone must not stay on.
    setTimeout(() => { if (document.hidden && $('hands-free').checked) handlers.hidden(); }, 500);
  });
}
$('flyout-answer').onclick = attempt(async () => {
  window.focus();
  returnToFlyout = true;
  await setFlyout(false);
});

let dragFrom = null;
$('flyout').onpointerdown = event => {
  if (state.can_float && event.button === 0 && !event.target.closest('button')) dragFrom = [event.screenX, event.screenY];
};
$('flyout').onpointerup = () => { dragFrom = null; };
$('flyout').onpointermove = attempt(async event => {
  if (!dragFrom || Math.hypot(event.screenX - dragFrom[0], event.screenY - dragFrom[1]) < 5) return;
  dragFrom = null;
  await api('POST', 'flyout/drag');
});
$('flyout').ondblclick = attempt(async event => {
  if (event.target.closest('button')) return;
  if (ownWindow) window.focus();
  await setFlyout(false);
});
$('flyout-stop').onclick = attempt(async () => {
  if (busy) await api('POST', 'stop');
  else silence();
});
// In the flyout a pause ends each sentence, so the button only pauses listening.
$('flyout-mic').onclick = attempt(() => listen(recording === 'listening' ? 'cancel' : 'start'));

// New versions

let putOff = [];
function showUpdate() {
  const {version, page, can_install, status, progress, problem} = state.update;
  $('update').hidden = !status && (!(problem || version) || putOff.includes(problem || version));
  $('update-text').textContent = status === 'downloading' ? t('Downloading OpenFall {version}: {progress}%', {version, progress})
    : status ? t('Installing the update. OpenFall closes and opens again by itself.')
    : said(problem) || t('OpenFall {version} is available.', {version});
  $('update-page').hidden = !page || Boolean(status);
  if (page) $('update-page').href = page;
  $('update-now').hidden = !can_install || Boolean(status);
  $('update-now').textContent = problem ? t('Try again') : t('Update now');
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
  const speaking = speech !== null;
  $('status').textContent = approvals ? t('Waiting for your permission')
    : recording === 'listening' ? t('Listening…')
    : recording === 'transcribing' ? t('Understanding your speech…')
    : text || (busy ? t('Working…') : speaking ? t('Speaking…') : t('Ready'));
  $('flyout-status').textContent = $('status').textContent;
  $('orb').className = recording === 'listening' ? 'listening'
    : busy || recording === 'transcribing' ? 'working' : speaking ? 'speaking' : '';
  $('flyout-answer').hidden = !approvals;
  $('flyout-stop').hidden = !busy && !speaking;
  $('flyout-mic').hidden = busy || speaking;
  $('flyout-mic').classList.toggle('listening', recording === 'listening');
  $('flyout-mic').title = recording === 'listening' ? t('Pause listening') : t('Speak');
  showSend();
  $('mic').disabled = busy || recording === 'transcribing';
  $('mic').classList.toggle('listening', recording === 'listening');
  $('mic').setAttribute('aria-label', recording === 'listening' ? t('Finish speaking') : t('Speak'));
}

function showApproval(event) {
  if (document.querySelector(`[data-approval="${event.id}"]`)) return;
  const card = make('div', 'approval');
  card.dataset.approval = event.id;
  card.append(make('strong', '', approvalTitle(event)), ...approvalDetails(event));
  const actions = make('div', 'actions');
  for (const [label, approved] of [[t('Don’t allow'), false], [t('Allow once'), true]]) {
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
    if (state?.phone) attempt(renderAccess)();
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
    showQueue(event.queue);
    if (!busy) endSpeech();  // The end may have been missed
  },
  queue(event) { showQueue(event.items); },
  undone(event) { markUndone(event.changes); },
  silence() { silence(); },
  recording(event) {
    recording = event.state;
    if (!event.nothing_said || busy) return;
    if ($('hands-free').checked) attempt(() => listen('start'))();
    else attempt(() => fallAsleep(false))();
  },
  wake() { attempt(wakeUp)(); },
  wake_note(event) {
    if (state) state.wake_note = event.text;
    $('wake-note').textContent = said(event.text);
  },
  servers() { if ($('settings').open) attempt(renderServers)(); },
  notice(event) { notice(said(event.text)); },
  update(event) {
    if (!state) return;
    state.update = event;
    showUpdate();
  },
  approval(event) {
    showApproval(event);
    if (!flyout || ownWindow) return;  // The browser's small window has a button for it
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
    if (!event.queued) stopSpeaking();  // The reply before it may still be read aloud
    // A new chat on a phone stays there, and a message that waited has its own chat
    if (conversation === null && !event.from_phone && !event.queued) {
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
      if (engine.ready) notice(t('Connected. Using {name}.', {name: said(engine.label)}));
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
  const count = (event.input + event.output).toLocaleString(locale);
  const parts = [
    event.requests === 1 ? t('1 AI request') : t('{count} AI requests', {count: event.requests}),
    event.estimated ? t('about {count} tokens', {count}) : t('{count} tokens', {count}),
    ...event.reused ? [t('{count} of them reused', {count: event.reused.toLocaleString(locale)})] : [],
  ];
  const line = make('div', 'usage', parts.join(' · '));
  line.title = t('Reused tokens are parts of the chat that the AI service still had. They cost much less.');
  append(line);
}

let lastUsage = null;
let replied = false;
function receive(event) {
  handlers[event.type]?.(event);
  if (event.conversation !== undefined && event.conversation === conversation) {
    showPartial(event.type === 'partial' ? event.text : '');
    if (['user', 'progress', 'reply', 'error', 'file', 'changes'].includes(event.type)) show(event);
    if (event.type === 'tool_start') addStep(event);
    if (event.type === 'tool_end') {
      const steps = [...document.querySelectorAll('.step.running')];
      const step = steps.find(item => item.dataset.call === event.id);
      if (step) finishStep(step, event);
    }
    if (event.text) $('flyout-text').textContent = said(event.text).replace(/[*`#]/g, '');
    if (event.type === 'usage') lastUsage = event;
    if (event.type === 'idle' && lastUsage) {
      showUsage(lastUsage);
      lastUsage = null;
    }
    if (!event.from_phone) {
      if (event.type === 'user') expectAnswer();
      if (state.settings.speak_replies) readAnswer(event);
      if (event.type === 'reply') replied = true;
      if (event.type === 'idle') {
        if (replied) attempt(afterAnswer)();
        else endSpeech();
        replied = false;
      }
    }
  }
  updateStatus(event.type === 'thinking' ? t('Thinking…') : '');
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
      document.body.replaceChildren(make('p', 'welcome', t('OpenFall opens again after the update. You can close this page.')));
      return;
    }
    $('status').textContent = t('Reconnecting…');
    setTimeout(connect, 1500);
  };
}

// Settings

const form = $('settings-form');

function renderProviderFields() {
  const provider = form.provider.value;
  const chosen = state.providers[provider];
  $('base-url-row').hidden = !['ollama', 'custom'].includes(provider);
  form.model.placeholder = provider === 'custom' ? t('Enter a model name') : t('Chosen automatically');
  const withKey = chosen && (chosen.needs_key || provider === 'custom') ? [provider] : [];
  $('keys').replaceChildren(...withKey.map(name => {
    const details = state.providers[name];
    const row = make('div', 'key');
    if (name === 'free') {
      row.append(make('p', '', details.has_key ? t('The free AI is connected.') : t(FREE_NOTE)));
      const connect = make('button', '', details.has_key ? t('Connect again') : t('Connect free AI'));
      connect.type = 'button';
      connect.onclick = settingsAttempt(async () => {
        await api('POST', 'free/connect');
        $('test-result').textContent = t('Sign in and agree in your browser, then come back here.');
      });
      row.append(connect);
    }
    const label = make('label', '', t('{name} key', {name: said(details.label)}));
    const input = make('input');
    input.type = 'password';
    input.autocomplete = 'off';
    input.dataset.provider = name;
    input.placeholder = details.key_saved ? t('Saved. Enter a new key to replace it.')
      : details.has_key ? t('Found on this computer') : t('Paste your key');
    label.append(input);
    if (name !== 'free') row.append(label);
    if (details.key_saved) {
      const remove = make('button', 'danger', t('Remove'));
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
    row.append(ownDirection(make('span', '', describe(item))), remove);
    return row;
  }));
  if (!items.length) $(kind).append(make('li', '', t('Nothing yet.')));
}

const REPEATS = {once: 'once', hourly: 'every hour', daily: 'every day', weekly: 'every week'};

// Other MCP servers

function showServers(servers) {
  $('servers').replaceChildren(...servers.map(server => {
    const item = make('li');
    const words = make('span', '', server.name);
    words.append(make('small', '', server.connecting ? t('Connecting…') : said(server.problem)
      || (server.tools === 1 ? t('Connected, with 1 tool') : t('Connected, with {count} tools', {count: server.tools}))));
    words.title = server.source;
    if (server.problem && !server.connecting) words.lastChild.className = 'problem';
    const add = (label, method, path, kind) => {
      const button = make('button', kind, label);
      button.type = 'button';
      button.setAttribute('aria-label', `${label}: ${server.name}`);
      button.onclick = serverAttempt(async () => showServers(await getJson(method, `servers/${server.id}${path}`)));
      item.append(button);
    };
    item.append(words);
    if (server.problem && !server.connecting) add(t('Try again'), 'POST', '/retry', '');
    add(t('Remove'), 'DELETE', '', 'danger');
    return item;
  }));
  if (!servers.length) $('servers').append(make('li', '', t('Nothing yet.')));
}
const renderServers = async () => showServers(await getJson('GET', 'servers'));
const serverAttempt = action => async () => {
  $('server-result').textContent = '';
  try { await action(); } catch (error) {
    $('server-result').textContent = error.message;
    $('server-result').scrollIntoView({block: 'nearest'});
  }
};
$('add-server').onclick = serverAttempt(async () => {
  const [source, name, secrets] = ['source', 'name', 'secrets'].map(field => $('server-' + field));
  showServers(await getJson('POST', 'servers', {source: source.value, name: name.value, secrets: secrets.value}));
  source.value = name.value = secrets.value = '';
  $('new-server').open = false;
});

async function openSettings() {
  await refresh();
  form.voice.replaceChildren(...Object.entries(state.voices).map(
    ([name, label]) => new Option(said(label), name)));
  form.provider.replaceChildren(new Option(t('Automatic'), 'auto'), ...Object.entries(state.providers).map(
    ([name, details]) => new Option(said(details.label), name)));
  form.language.replaceChildren(
    new Option(t('System language ({name})', {name: state.languages[state.system_language]}), 'auto'),
    ...Object.entries(state.languages).map(([code, label]) => new Option(label, code)));
  form.interface.replaceChildren(
    new Option(t('System language ({name})', {name: INTERFACES[chosenInterface()]}), 'auto'),
    ...Object.entries(INTERFACES).map(([code, label]) => new Option(label, code)));
  $('about').textContent = [
    t('OpenFall {version} on {system}, with {count} tools.', {version: state.version, system: state.system, count: state.tools}),
    ...state.shortcut_problem ? [said(state.shortcut_problem), t('Use the Stop button instead.')]
      : [t('Ctrl+Alt+Q stops a task from anywhere.')],
  ].join(' ');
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
  $('autostart').checked = state.autostart;
  $('wake-note').textContent = said(state.wake_note);
  $('test-result').textContent = $('check-result').textContent = $('autostart-result').textContent = '';
  $('plugin-errors').textContent = Object.entries(state.plugin_errors)
    .map(([name, error]) => t('Plugin {name} did not load: {error}', {name, error})).join('\n');
  renderProviderFields();
  $('apps-problem').textContent = '';
  await renderAccess();
  showSavedAccess();
  $('server-result').textContent = '';
  await renderServers();
  await renderSaved('memories', t('Forget'), memory => memory.text);
  await renderSaved('schedules', t('Cancel'), item =>
    `${new Date(item.due).toLocaleString(locale)} (${t(REPEATS[item.repeat] ?? item.repeat)}): ${item.task}`);
  $('settings').showModal();
}

// The system keeps this choice, so it is not one of the settings.
async function saveAutostart() {
  const on = $('autostart').checked;
  $('autostart-result').textContent = '';
  if (on === state.autostart) return true;
  try {
    state = await getJson('PUT', 'autostart', {on});
    return true;
  } catch (error) {
    $('autostart').checked = state.autostart;
    $('autostart-result').textContent = error.message;
    $('autostart').scrollIntoView({block: 'center'});
    return false;
  }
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
  const before = state.settings.interface;
  state = await getJson('PUT', 'settings', settings);
  if (state.settings.interface !== before && await saveAutostart()) {
    location.reload();  // In the other language
    return false;
  }
  renderChats();
  renderProviderFields();
  attempt(findEngine)();
  return saveAutostart();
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
  t('Hello! I am OpenFall. Just tell me what you need.'),
  form.voice.value));
$('test-connection').onclick = settingsAttempt(async () => {
  if (!await saveSettings()) return;
  $('test-result').textContent = t('Connecting…');
  const models = await getJson('GET', 'models');
  $('models').replaceChildren(...models.map(name => new Option(name, name)));
  $('test-result').textContent = models.length === 1
    ? t('Connected. 1 model is available.')
    : t('Connected. {count} models are available.', {count: models.length});
});

// Composer

function resizeInput() {
  const input = $('input');
  input.style.height = 'auto';
  input.style.height = input.scrollHeight + 'px';
  showSend();
}

// On this computer a file is shown in its folder. It is not opened, because it could be a program.
const fileAction = {label: 'Show in folder', sign: 'folder', run: file => api('POST', `files/${file.id}/reveal`)};

async function ask(text, files = []) {
  if (!(text || files.length)) return false;
  stopSpeaking();
  const sent = await getJson('POST', 'chat', {text, conversation, files});
  filesWereSent(files.map(id => ({id})));
  if (sent.queued && conversation === null) {
    await refresh();
    await openChat(sent.conversation);
  }
  return true;
}

$('composer').onsubmit = event => {
  event.preventDefault();
  attempt(async () => {
    if (isCopying()) throw new Error(t('Wait until the files are copied.'));
    if (!await ask($('input').value.trim(), attached.map(file => file.id))) return;
    $('input').value = '';
    resizeInput();
  })();
};
$('input').oninput = resizeInput;
prepareAttaching();
prepareSearch(renderChats);
showSend();
$('input').onkeydown = event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $('composer').requestSubmit();
  }
};
$('mic').onclick = attempt(() => listen(recording === 'listening' ? 'stop' : 'start'));
$('stop').onclick = attempt(async () => {
  silence();
  if (busy) await api('POST', 'stop');
});
$('hands-free').onchange = attempt(async event => {
  if (!event.target.checked) {
    if (recording === 'listening') await listen('cancel');
    return;
  }
  await setFlyout(true);
  if (!flyout && !state.can_float) notice(t('This browser has no small window, so OpenFall listens in this page. Chrome and Edge have one.'));
  if (!busy && recording === 'off') await listen('start');
});
$('new-chat').onclick = newChat;
$('open-settings').onclick = attempt(openSettings);
$('check-update').onclick = async () => {
  $('check-result').textContent = t('Looking…');
  try {
    const {version} = await getJson('POST', 'update/check');
    putOff = [];
    showUpdate();
    $('check-result').textContent = version ? t('OpenFall {version} is available.', {version}) : t('This is the newest version.');
  } catch (error) {
    $('check-result').textContent = error.message;
  }
};
$('quit').onclick = settingsAttempt(async () => {
  await api('POST', 'quit');
  document.body.replaceChildren(make('p', 'welcome', t('OpenFall is closed. You can close this page.')));
  finished = true;
});
$('menu').onclick = () => document.body.classList.toggle('show-chats');

attempt(async () => {
  const code = location.hash.slice(1);
  history.replaceState(null, '', '/');
  try {
    if (code) {
      token = (await getJson('POST', 'open', {code})).token;
      sessionStorage.setItem('token', token);
    }
    state = await getJson('GET', 'state');
    await loadInterface(state.settings.interface);
  } finally {
    document.body.classList.remove('loading');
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
  if (state.phone) {
    await renderAccess();
    if (!state.settings.tunnel && !access.tailscale.joining) openTailscale();
  }
  await findEngine();
})();
// Installing or signing in happens in another window, so look again on the way back.
window.onfocus = () => { if (engine && !engine.ready) attempt(findEngine)(); };
