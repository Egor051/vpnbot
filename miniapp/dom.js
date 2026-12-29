// What both forms of the page are made of: an element, the words of the reader's language, the chips
// under a name, and what stands under a form — the size of its text, a copy of it and the button that
// sends it. It writes nothing anywhere: the text goes to the bot through Telegram.WebApp.sendData, and
// the bot checks it, shows the difference and asks for the confirmation.

import { SEND_MAX, builtinOf, byteLength } from './core.js';
import { STRINGS } from './strings.js';

export const telegram = window.Telegram && window.Telegram.WebApp;

let words = STRINGS[(navigator.language || '').startsWith('ru') ? 'ru' : 'en'];

/** The language the bot says its reader has. */
export function speak(language) {
  words = STRINGS[language];
  document.documentElement.lang = language;
}

export const say = (key, params = {}) => Object.entries(params).reduce((text, [name, value]) => text.replaceAll(`{${name}}`, value), words[key]);

/** An element: its attributes (`on…` — listeners, `text` — its text), then its children. */
export function make(tag, attributes = {}, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (value === false || value === null || value === undefined) continue;
    if (name === 'text') element.textContent = value;
    else if (name.startsWith('on')) element.addEventListener(name.slice(2), value);
    else if (name === 'value') element.value = value;
    else element.setAttribute(name, value === true ? '' : value);
  }
  element.append(...children.filter(Boolean));
  return element;
}

export function options(select, items, chosen) {
  for (const [value, text] of items) select.append(make('option', { value, text }));
  select.value = chosen;
  return select;
}

/** Under the name that is being typed in `input`: what can go into it. They go when it loses the focus. */
export function withChips(state, input) {
  const other = { route: 'routeWord' };
  const known = [...builtinOf(state).map((name) => [name, say(other[name] || name)]), ...state.placeholders.map((ph) => [ph.name, ph.value || say('own')])];
  const put = (name) => {
    const text = `{${name}}`;
    const at = input.selectionStart ?? input.value.length;
    input.setRangeText(text, at, input.selectionEnd ?? at, 'end');
    input.dispatchEvent(new Event('input'));
    input.focus();
  };
  let chips = null;
  input.addEventListener('focus', () => {
    if (chips) return;
    chips = make('div', { class: 'chips' }, make('span', { class: 'hint', text: say('insert') }), ...known.map(([name, about]) => make(
      // Nothing on mousedown: the field keeps the focus and the phone its keyboard.
      'button', { type: 'button', class: 'chip', onmousedown: (event) => event.preventDefault(), onclick: () => put(name) },
      `{${name}} `, make('span', { text: about }))));
    input.after(chips);
  });
  input.addEventListener('blur', () => {
    // A chip that is being pressed keeps the focus here; anything else closes them.
    chips?.remove();
    chips = null;
  });
  return input;
}

/** What stands under a form. *write*: its text now; *opened*: the text it was opened with, which nobody
 * has to send — null for one that can be sent as it is. `refresh(problems)` follows every change. */
export function sender(write, opened) {
  let ready = false;
  const size = make('p', { class: 'hint', role: 'status' });
  const whole = make('p', { class: 'problem' });
  const send = () => {
    if (ready && telegram) telegram.sendData(write());
  };
  const copy = () => {
    const done = () => {
      copyButton.textContent = say('copied');
      setTimeout(() => { copyButton.textContent = say('copy'); }, 1500);
    };
    const byHand = () => {
      const area = make('textarea', { readonly: true });
      area.value = write();
      document.body.append(area);
      area.select();
      document.execCommand('copy');
      area.remove();
      done();
    };
    if (navigator.clipboard) navigator.clipboard.writeText(write()).then(done, byHand);
    else byHand();
  };
  const copyButton = make('button', { type: 'button', class: 'wide plain', onclick: copy });
  const sendButton = make('button', { type: 'button', class: 'wide main', onclick: send });
  telegram.MainButton?.onClick(send);
  return {
    parts: [whole, size, copyButton, make('p', { class: 'hint', text: say('note') }), telegram.MainButton?.setParams ? null : sendButton].filter(Boolean),
    refresh(problems) {
      const text = write();
      const bytes = byteLength(text);
      ready = !problems.length && text !== opened && bytes <= SEND_MAX;
      whole.textContent = problems.filter((problem) => problem.where === null).map((p) => say(`problem_${p.code}`, p.params)).join(' ')
        || (bytes > SEND_MAX ? say('tooLong', { max: SEND_MAX }) : '');
      size.textContent = say('size', { size: bytes, max: SEND_MAX });
      copyButton.textContent = say('copy');
      copyButton.hidden = bytes <= SEND_MAX;
      const label = problems.length ? say('fix', { count: problems.length }) : text === opened ? say('same') : say('send');
      sendButton.textContent = label;
      sendButton.disabled = !ready;
      const main = telegram.MainButton;
      if (main && main.setParams) main.setParams({ text: label, is_active: ready, is_visible: true });
      if (text === opened) telegram.disableClosingConfirmation?.();
      else telegram.enableClosingConfirmation?.();
    },
  };
}
