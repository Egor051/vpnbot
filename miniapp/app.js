// The page of the editor (docs/miniapp.md): what the bot sent in the address says which form it opens —
// of a template, here, or of a key type of the admin's own, typeform.js. What the form of a template
// knows is in core.js, what both are made of in dom.js.

import {
  ALL, GROUPS, ORDERS, documentOf, membersOf, namedServers, nextMember, orderMatters, ownType, previewOf, problemsOf, readAddress, routeOf,
  serversOf, stateOf,
} from './core.js';
import { make, options, say, sender, speak, telegram, withChips } from './dom.js';
import { typeStateOf } from './keytype.js';
import { typeForm } from './typeform.js';

const page = document.getElementById('page');

let state = null;
let under = null; // what stands under the form

// ── the fields of the template ──────────────────────────────────────────────

const problemLines = new Map(); // where → its line under the field

function problemLine(where) {
  const line = make('p', { class: 'problem', id: `problem-${where}` });
  problemLines.set(where, line);
  return line;
}

function textField(field, tag, label, extra = {}) {
  const input = make(tag, { ...extra, id: `field-${field}`, 'aria-describedby': `problem-${field}`, oninput: () => {
    state[field] = input.value;
    refresh();
  } });
  input.value = state[field];
  return make('label', { class: 'field' }, label, input, problemLine(field));
}

function choice(field, label, names) {
  const select = options(make('select', { onchange: () => {
    state[field] = select.value;
    refresh();
  } }), names.map((name) => [name, say(name)]), state[field]);
  return make('label', { class: 'field' }, label, select);
}

// ── the keys ────────────────────────────────────────────────────────────────

const list = make('ol', { class: 'keys' });

const CHOOSE = 'choose';
const relayName = (relay) => `Relay ${relay.name}${relay.served ? '' : ` (${say('off')})`}`;

/** The servers of a key. A bot of protocol 1 knows no «all» and no list: it is offered one relay at a time. */
function routes() {
  const groups = Object.keys(GROUPS).map((group) => [group, say(group)]);
  if (state.protocol >= 2) return [[ALL, say('all')], ['direct', say('direct')], ...groups, [CHOOSE, say('choose')]];
  return [['direct', say('direct')], ...state.relays.map((relay) => [`relay:${relay.name}`, relayName(relay)]), ...groups];
}

/** «Choose…»: main and every relay to tick; the last tick cannot be taken away. */
function serverBoxes(member, index) {
  const known = [null, ...state.relays.map((relay) => relay.name)];
  const label = (name) => {
    if (name === null) return 'main';
    const relay = state.relays.find((one) => one.name === name);
    return relay ? relayName(relay) : `Relay ${name} (${say('gone')})`;
  };
  const gone = namedServers(member.route).filter((name) => !known.includes(name));
  const boxes = [...known, ...gone].map((name) => {
    const box = make('input', { type: 'checkbox', onchange: () => {
      const now = namedServers(member.route).filter((one) => one !== name);
      member.route = routeOf(box.checked ? [...now, name] : now);
      lock();
      refresh();
    } });
    box.checked = namedServers(member.route).includes(name);
    return [box, make('label', { class: 'box' }, box, label(name))];
  });
  const lock = () => {
    const ticked = boxes.filter(([box]) => box.checked);
    for (const [box] of boxes) box.disabled = ticked.length === 1 && box.checked;
  };
  lock();
  return make('div', { class: 'boxes', role: 'group', 'aria-label': `${say('route')}: ${index + 1}` }, ...boxes.map(([, row]) => row));
}

function move(from, to) {
  if (to < 0 || to >= state.members.length) return;
  state.members.splice(to, 0, ...state.members.splice(from, 1));
  drawKeys();
  refresh();
}

function drag(event, item) {
  if (event.button > 0) return;
  event.preventDefault();
  const handle = event.currentTarget;
  handle.setPointerCapture(event.pointerId);
  item.classList.add('dragged');
  let start = event.pageY;

  const follow = (moved) => {
    if (moved.clientY < 70) window.scrollBy(0, -14);
    else if (moved.clientY > window.innerHeight - 70) window.scrollBy(0, 14);
    const y = moved.clientY + window.scrollY;
    const middle = item.offsetTop + item.offsetHeight / 2 + y - start;
    const before = item.previousElementSibling;
    const after = item.nextElementSibling;
    const was = item.offsetTop;
    if (before && middle < before.offsetTop + before.offsetHeight / 2) before.before(item);
    else if (after && middle > after.offsetTop + after.offsetHeight / 2) after.after(item);
    start += item.offsetTop - was;
    item.style.transform = `translateY(${y - start}px)`;
  };
  const drop = () => {
    handle.removeEventListener('pointermove', follow);
    handle.removeEventListener('pointerup', drop);
    handle.removeEventListener('pointercancel', drop);
    const order = [...list.children].map((one) => Number(one.dataset.index));
    state.members = order.map((index) => state.members[index]);
    drawKeys();
    refresh();
  };
  handle.addEventListener('pointermove', follow);
  handle.addEventListener('pointerup', drop);
  handle.addEventListener('pointercancel', drop);
}

/** The field «Servers» and, while they are chosen one by one, the boxes under it. */
function serversField(member, index) {
  const groups = routes();
  // `picking` stays while the boxes are open: «main only» may be what is ticked so far.
  if (state.protocol >= 2) member.picking ??= !groups.some(([value]) => value === member.route);
  const chosen = member.picking ? CHOOSE : member.route;
  const select = options(make('select', { 'aria-label': `${say('route')}: ${index + 1}`, onchange: () => {
    member.picking = select.value === CHOOSE;
    if (member.picking) {
      const now = serversOf(state, member.route);
      member.route = routeOf(now.length ? now : [null]);
    } else member.route = select.value;
    draw();
    refresh();
  } }), groups.some(([value]) => value === chosen) ? groups : [...groups, [chosen, chosen]], chosen);
  const under = make('div', {});
  const draw = () => under.replaceChildren(...(member.picking ? [serverBoxes(member, index)] : []));
  draw();
  return [select, under];
}

/** The key types to choose from; one that is gone meanwhile stays shown until another is chosen. */
function keyTypes(chosen) {
  const known = membersOf(state);
  return [...known.map((value) => [value, ownType(state, value)?.name || say(value)]), ...(known.includes(chosen) ? [] : [[chosen, chosen]])];
}

function keyCard(member, index) {
  const change = (field) => (event) => {
    member[field] = event.target.value;
    refresh();
  };
  const icon = (sign, label, act, disabled = false) => make('button', {
    type: 'button', class: 'icon', text: sign, title: say(label), 'aria-label': `${say(label)}: ${index + 1}`, disabled, onclick: act });
  const name = withChips(state, make('input', {
    type: 'text', placeholder: say('keyName'), 'aria-label': `${say('name')}: ${index + 1}`, 'aria-describedby': `problem-${index}`,
    autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', oninput: change('name') }));
  name.value = member.name;
  const handle = make('button', { type: 'button', class: 'icon handle', text: '⠿', title: say('drag'), 'aria-hidden': 'true', tabindex: '-1' });
  const [servers, boxes] = serversField(member, index);
  const item = make(
    'li', { class: 'key', 'data-index': String(index) },
    make('div', { class: 'bar' }, handle, make('span', { class: 'number', text: String(index + 1) }),
      icon('↑', 'up', () => step(index, -1), index === 0), icon('↓', 'down', () => step(index, 1), index === state.members.length - 1),
      icon('✕', 'remove', () => {
        state.members.splice(index, 1);
        drawKeys();
        refresh();
      })),
    make('div', { class: 'pair' },
      options(make('select', { 'aria-label': `${say('key')}: ${index + 1}`, onchange: change('member') }),
        keyTypes(member.member), member.member),
      servers),
    boxes, name, problemLine(index), make('p', { class: 'shown' }));
  handle.addEventListener('pointerdown', (event) => drag(event, item));
  return item;
}

/** A move by an arrow keeps the focus on the arrow of the same key. */
function step(index, by) {
  move(index, index + by);
  const buttons = list.children[index + by]?.querySelectorAll('.icon');
  const same = buttons && buttons[by < 0 ? 1 : 2];
  (same && !same.disabled ? same : buttons?.[by < 0 ? 2 : 1])?.focus();
}

function drawKeys() {
  for (const where of [...problemLines.keys()]) if (typeof where === 'number') problemLines.delete(where);
  list.replaceChildren(...state.members.map(keyCard));
}

// ── what follows every change ───────────────────────────────────────────────

const names = make('ol', { class: 'names' });
const orderNote = make('p', { class: 'hint', hidden: true });

function refresh() {
  const problems = problemsOf(state);
  for (const [where, line] of problemLines) {
    const found = problems.find((problem) => problem.where === where);
    line.textContent = found ? say(`problem_${found.code}`, found.params) : '';
    document.querySelector(`[aria-describedby="${line.id}"]`)?.setAttribute('aria-invalid', String(Boolean(found)));
  }
  orderNote.hidden = state.protocol < 2 || !state.members.length || orderMatters(state);
  const shown = previewOf(state);
  [...list.children].forEach((item, i) => {
    item.querySelector('.shown').textContent = shown.filter(({ from }) => from === i).map(({ name }) => name).join(' · ');
  });
  names.replaceChildren(...(shown.length ? shown.map(({ name }) => make('li', { text: name || '—' }))
    : [make('p', { class: 'hint', text: say(state.members.length ? 'previewNone' : 'none') })]));
  under.refresh(problems);
}

// ── the start ───────────────────────────────────────────────────────────────

function fail(code) {
  page.replaceChildren(make('div', { class: 'failed' }, make('p', { text: say(`error_${code}`) })));
}

function templateForm(opened) {
  state = opened;
  document.title = say('title');
  under = sender(() => documentOf(state), documentOf(state));
  drawKeys();
  orderNote.textContent = say('orderOne');
  page.replaceChildren(...[
    textField('name', 'input', say('name'), { type: 'text', autocomplete: 'off' }),
    ...(state.protocol >= 2 ? [
      make('div', { class: 'pair' }, choice('kind', say('style'), ['basic', 'extended']), choice('order', say('order'), ORDERS)),
      orderNote, choice('access', say('access'), ['approved', 'admins']),
    ] : [make('div', { class: 'pair' }, choice('kind', say('style'), ['basic', 'extended']), choice('access', say('access'), ['approved', 'admins']))]),
    make('details', {}, make('summary', { text: say('descriptions') }), make('p', { class: 'hint', text: say('descriptionHint') }),
      textField('description', 'textarea', say('description')), textField('descriptionEn', 'textarea', say('descriptionEn'))),
    make('h2', { text: say('keys') }), make('p', { class: 'hint', text: say('keysHint') }), list,
    make('button', { type: 'button', class: 'wide plain', text: `+ ${say('add')}`, onclick: () => {
      state.members.push(nextMember(state));
      drawKeys();
      refresh();
      list.lastElementChild.scrollIntoView({ block: 'center' });
    } }),
    make('h2', { text: say('preview') }), names, ...under.parts,
  ]);
  refresh();
}

function start() {
  let [form, opened] = [];
  try {
    const said = readAddress(window.location.hash);
    [form, opened] = said.w === 'type' ? [typeForm, typeStateOf(said)] : [templateForm, stateOf(said)];
  } catch (error) {
    fail(['empty', 'damaged', 'protocol'].includes(error.message) ? error.message : 'damaged');
    return;
  }
  speak(opened.language);
  if (!telegram) {
    fail('telegram');
    return;
  }
  telegram.ready();
  telegram.expand();
  telegram.disableVerticalSwipes?.(); // a drag of a key must not close the page
  form(opened, page);
}

start();
