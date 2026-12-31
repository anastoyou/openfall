'use strict';

// What the OpenFall app adds to the phone page: live speech, the small window above other
// apps, and tasks that operate the phone itself. In a browser none of this exists.
// The app is in mobile/. It offers OpenFallApp, and tells the page things through fromApp.

const app = window.OpenFallApp ?? null;
let about = app ? JSON.parse(app.about()) : {};
const popup = Boolean(about.popup);
document.body.classList.toggle('popup', popup);

const SPEECH = {'en-IN': 'English', 'ml-IN': 'മലയാളം', 'hi-IN': 'हिन्दी', 'ar-SA': 'العربية'};
let language = localStorage.getItem('language') ?? '';
let target = about.can_control && localStorage.getItem('target') === 'phone' ? 'phone' : 'computer';
let listening = false;
let spoken = false;  // The task that is running was asked by voice

// Which device a task operates

function showTarget() {
  $('target').hidden = !about.can_control;
  for (const button of $('target').children) button.setAttribute('aria-pressed', button.value === target);
  $('input').placeholder = listening ? t('Listening…') : target === 'phone' ? t('Message this phone') : t('Message your computer');
}
function chooseTarget(event) {
  const chosen = event.target.closest('button')?.value;
  if (!chosen) return;
  if (chosen === 'phone' && !about.control) {
    openGuide();
    return;
  }
  target = chosen;
  localStorage.setItem('target', target);
  showTarget();
  if (conversation === null) newChat();
}

// The computer asks for one action at a time, and only an app that may do it says so.
function offerControl() {
  if (about.can_control && socket?.readyState === 1)
    socket.send(JSON.stringify({type: 'handset', on: Boolean(about.control)}));
}
async function answerComputer(answer) {
  for (const wait of [500, 1500, 4000, 0]) {
    try { await api('POST', 'handset', answer); return; } catch (error) {
      if (error.status === 422 && answer.screen)  // Otherwise it would wait in vain
        return answerComputer({id: answer.id, ok: false, text: 'It was done, but the screen could not be read. Look at it with a picture.'});
      if (!wait || error.status) return;  // The computer gives up by itself
      await new Promise(resolve => setTimeout(resolve, wait));
    }
  }
}

// The iPhone app sends messages without this page, for Siri and the share menu.
const tellApp = () => app?.remember?.(token, JSON.stringify(find));

// Speaking

function listen() {
  stopSpeaking();
  app.listen(language);
}
function toggleListening() {
  if (listening) app.finish();
  else listen();
}
async function sendSpoken(text, guesses) {
  $('input').value = text;
  $('input').oninput();
  spoken = true;
  await ask(text, attached.map(file => file.id).filter(Boolean), '', {[language || about.language]: guesses});
  $('input').value = '';
  $('input').oninput();
}

// After a spoken answer the user can go on talking. Silence ends the conversation.
async function afterAnswer() {
  const again = spoken && about.speech && popup;
  if (!speech) return;
  if (await endSpeech() && again && !busy && !document.hidden) listen();
}

// The orb, here and above other apps

let lastState = '';
function showState(state, text = '') {
  $('orb').className = state;
  const next = JSON.stringify([state, shorten(text)]);
  if (!app || next === lastState) return;
  lastState = next;
  app.show(state, shorten(text));
}
function currentStep() {
  const step = [...document.querySelectorAll('.step.running')].at(-1);
  return step ? step.dataset.label : t('Thinking…');
}

const fromAppHandlers = {
  about(event) {
    about = {...about, ...event};
    if (!about.control && target === 'phone') target = 'computer';
    offerControl();
    showTarget();
    if ($('phone-settings').open) renderPhoneSettings();
    if ($('guide').open) renderGuide();
    if (popup && away && about.control) {  // Shows above the settings that it worked
      away = false;
      app.open();
    }
  },
  listening() { listening = true; },
  level(event) { $('orb').style.setProperty('--level', event.value); },
  heard(event) {
    $('input').value = event.text;
    $('input').oninput();
    if (!event.last) return;
    listening = false;
    return sendSpoken(event.text, event.guesses);
  },
  ended(event) {  // Without words
    listening = false;
    if (event.problem) notice(said(event.problem));
  },
  done(event) { return answerComputer(event.answer); },
  wake() {
    if (away) {  // Back from the settings, so first the guide tells how it went
      away = false;
      showResult();
      return;
    }
    $('guide').close();
    listen();
  },
  stop() {
    silence();
    return api('POST', 'stop');
  },
  notice(event) { notice(said(event.text)); },
  shared(event) {  // From the share menu of another app
    $('input').value = [$('input').value, event.text].filter(Boolean).join('\n');
    $('input').oninput();
  },
};
window.fromApp = event => {
  const work = fromAppHandlers[event.type]?.(event);
  work?.catch?.(error => notice(error.message));
  if (event.type === 'level') return;
  showTarget();
  updateStatus();
};

// What the app may do. Only in the app itself, because Android shows its questions there.

const PHONE_SETTINGS = [
  ['assistant', 'Floating assistant', 'A small orb above other apps. Tap it to talk or type.'],
  ['control', 'Control this phone', 'The AI can read the screen, tap and type for you. Android calls this accessibility.'],
  ['wake', '“Hey OpenFall”', 'Starts listening when you say it. The microphone stays on, the sound stays on this phone, and it uses more battery.'],
  ['pictures', 'Pictures of the screen', 'The AI may also look at the screen, not only read its words.'],
];
function openPhoneSettings() {
  about = JSON.parse(app.about());
  renderPhoneSettings();
  $('drawer').close();
  $('phone-settings').showModal();
}
function renderPhoneSettings() {
  const rows = PHONE_SETTINGS.filter(([name]) => name in about).map(([name, label, text]) => {
    const row = make('button', 'row setting');
    row.setAttribute('role', 'switch');
    row.setAttribute('aria-checked', about[name]);
    const words = make('span', '', t(label));
    words.append(make('small', '', name === 'wake' && said(about.wake_note) || t(text)));
    row.append(words, make('i', 'switch'));
    row.onclick = () => name === 'control' && !about.control ? openGuide() : app.set(name, !about[name]);
    return row;
  });
  const speech = make('label', 'row setting');
  const choice = make('select');
  choice.append(new Option(t('Phone’s language'), ''), ...Object.entries(SPEECH).map(([code, name]) => new Option(name, code, false, code === language)));
  choice.onchange = () => {
    language = choice.value;
    localStorage.setItem('language', language);
  };
  speech.append(make('span', '', t('Language I speak')), choice);
  rows.push(speech);
  if (about.can_control) {
    const apps = make('button', 'row setting');
    const words = make('span', '', t('Private apps'));
    words.append(make('small', '', t('The AI never sees or touches these.')));
    apps.append(words);
    apps.onclick = renderPrivateApps;
    rows.push(apps);
  }
  if (about.help && !('restricted' in about)) rows.push(make('p', '', said(about.help)));
  $('phone-choices').replaceChildren(...rows);
}
function renderPrivateApps() {
  $('phone-choices').replaceChildren(...JSON.parse(app.apps()).map(item => {
    const row = make('button', 'row');
    row.setAttribute('role', 'switch');
    row.setAttribute('aria-checked', item.private);
    row.append(make('span', '', item.name), make('i', 'switch'));
    row.onclick = () => {
      item.private = !item.private;
      row.setAttribute('aria-checked', item.private);
      app.hide(item.package, item.private);
    };
    return row;
  }));
}

// How to turn on "Control this phone". Android lets no app do that by itself, or open the page
// with its switch. So the guide names each thing to tap, before the user leaves.

let tried = false;  // The user has been in the settings, and it is still off
let away = false;  // They have not come back yet
function openGuide() {
  about = JSON.parse(app.about());
  tried = away = false;
  renderGuide();
  $('guide').showModal();
}
function guideSteps(...texts) {
  const list = make('ol');
  for (const text of texts) addInline(list.appendChild(make('li')), text);
  return list;
}
function guideButton(label, action) {
  const button = make('button', 'button primary', label);
  button.onclick = action;
  return button;
}
const leaveTo = place => () => {
  tried = away = true;
  app.ask(place);
};
function renderGuide() {
  const state = make('p', about.control ? 'on' : tried ? 'off' : '');
  state.setAttribute('role', 'status');
  if (about.control) {
    addInline(state, t('It is on. To use it, choose **This phone** next to your message.'));
    $('guide-steps').replaceChildren(state, guideButton(t('Done'), closeGuide));
    return;
  }
  state.textContent = tried ? t('It is still off. Go through the steps again.')
    : t('Only you can turn this on, in the settings of Android. These are the steps:');
  const name = about.control_name ?? 'OpenFall';  // As the settings show it
  const parts = [state, guideSteps(
    t('Tap **Open the settings** below.'),
    ...about.samsung
      ? [t('Tap **Installed apps**, near the end of the page. If you see OpenFall already, skip this step.'), t('Tap **{name}**.', {name})]
      : [t('Tap **{name}**. It is under **Downloaded apps** or a similar title.', {name})],
    t('Turn on the switch at the top, then tap **Allow**.'),
    popup ? t('Tap the orb to come back. OpenFall then shows whether it is on.') : t('Come back to OpenFall. It then shows whether it is on.'),
  ), guideButton(t('Open the settings'), leaveTo('control'))];
  if (about.restricted) {
    const more = make('details');
    more.open = tried;
    more.append(make('summary', '', t('Android says “Restricted setting” or “App was denied access”?')), guideSteps(
      t('Close that message and come back here.'),
      t('Tap **Open the app info** below.'),
      t('Tap the three dots at the top, then **Allow restricted settings**. This is only there after Android has shown the message.'),
      t('Confirm with your PIN or fingerprint, come back here, and start again with step 1.'),
    ), guideButton(t('Open the app info'), leaveTo('info')));
    parts.push(more);
  } else if (about.help) {  // An older app
    parts.push(make('p', '', said(about.help)));
  }
  $('guide-steps').replaceChildren(...parts);
}
const closeGuide = () => $('guide').close();
function showResult() {  // The user came back
  if (document.hidden || !$('guide').open) return;
  about = JSON.parse(app.about());
  renderGuide();
  $('guide').scrollTop = 0;
}
document.addEventListener('visibilitychange', showResult);

// Called by the page when it starts
function prepareAssistant() {
  if (!app) return;
  $('open-phone-settings').hidden = popup;
  $('open-phone-settings').onclick = openPhoneSettings;
  $('close-phone-settings').onclick = () => $('phone-settings').close();
  $('close-guide').onclick = closeGuide;
  $('guide').onclose = () => { away = false; };
  $('target').onclick = chooseTarget;
  $('expand').onclick = () => app.ask('app');
  $('close-popup').onclick = () => {
    stopSpeaking();
    app.close();
  };
  $('mic').setAttribute('aria-label', about.speech ? t('Speak') : t('Hold to speak'));
  showTarget();
}
