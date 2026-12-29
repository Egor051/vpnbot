// The form of a key type of the admin's own (docs/miniapp.md). What it knows of a type is in keytype.js.

import { MEMBERS } from './core.js';
import { make, options, say, sender, withChips } from './dom.js';
import {
  CONCURRENCY, CONNECTIONS, SETTINGS, activeOf, boundsOf, leftOut, limitsConnections, lockedOf, readImport, setBase, settingsOf, takeImport,
  typeDocumentOf, typePreviewOf, typeProblemsOf,
} from './keytype.js';
import { STRINGS } from './strings.js';

const RESERVED = Object.values(STRINGS).flatMap((words) => Object.keys(MEMBERS).map((member) => words[member]));
const SHARED = [CONNECTIONS, CONCURRENCY];
const NAMES_SHOWN = 15;
const POST = ['scMaxEachPostBytes', 'scMinPostsIntervalMs'];
const GROUPS = [
  ['groupMask', ['fingerprint', 'spiderX']],
  ['groupTransport', ['mode', 'xPaddingBytes', 'noGRPCHeader', ...POST]],
  ['groupConnections', Object.keys(SETTINGS).filter((name) => name.startsWith('xmux.'))],
];

const short = (name) => name.split('.').pop();
/** «Режим передачи (mode)». */
const titled = (name) => `${say(`set_${short(name)}`)} (${short(name)})`;

export function typeForm(state, page) {
  document.title = say('typeTitle');
  const under = sender(() => typeDocumentOf(state), state.code ? typeDocumentOf(state) : null);
  const lines = new Map(); // where → [the line of its problem, its field]
  const rows = new Map(); // a setting → everything of it
  const body = make('div', {}); // what depends on the base

  /** A field with its label, what is said about it and the line of its problem. */
  function row(where, label, input, ...about) {
    const id = `at-${where.replace('.', '-')}`;
    input.id = id;
    input.setAttribute('aria-label', label); // the chips of a name open inside its label
    const hints = about.filter(Boolean).map((text, i) => make('p', { class: 'hint', id: `${id}-hint-${i}`, text }));
    const problem = make('p', { class: 'problem', id: `${id}-problem` });
    input.setAttribute('aria-describedby', [problem, ...hints].map((line) => line.id).join(' '));
    lines.set(where, [problem, input]);
    const head = input.type === 'checkbox' ? make('label', { class: 'box' }, input, label) : make('label', { class: 'field' }, label, input);
    return make('div', { class: 'setting' }, head, problem, ...hints);
  }

  // ── a setting ─────────────────────────────────────────────────────────────

  /** What an empty field means now. */
  function usual(name) {
    if (name === 'fingerprint' || name === 'spiderX') return say(`usual_${name}`);
    if (name === 'mode') return say('usual_mode', { mode: state.usualMode });
    return say(name.startsWith('xmux.') && !name.endsWith('hKeepAlivePeriod') && limitsConnections(state) ? 'usual_unlimited' : 'usual_client');
  }

  function limitsText(name) {
    const { kind, words } = SETTINGS[name];
    if (name === 'mode') return state.limits.modes.length < words.length ? say('modeServer', { known: state.limits.modes.join(', ') }) : '';
    if (kind !== 'range' && kind !== 'number') return '';
    const [low, high] = boundsOf(name, state.limits);
    const server = name === 'xPaddingBytes' || name === 'scMaxEachPostBytes';
    return say(kind === 'number' ? 'boundsNumber' : server ? 'boundsServer' : 'bounds', { low, high });
  }

  function settingField(name) {
    const { kind, words } = SETTINGS[name];
    const now = state.values[name];
    const change = (event) => {
      state.values[name] = kind === 'flag' ? event.target.checked : event.target.value;
      refresh();
    };
    let input;
    if (kind === 'word') {
      const offered = name === 'mode' ? state.limits.modes : words;
      const items = [['', say('usual', { what: usual(name) })], ...[...offered, ...(now && !offered.includes(now) ? [now] : [])].map((word) => [word, word])];
      input = options(make('select', { onchange: change }), items, now);
    } else if (kind === 'flag') {
      input = make('input', { type: 'checkbox', onchange: change });
      input.checked = now;
    } else {
      input = make('input', { type: 'text', inputmode: kind === 'number' ? 'numeric' : null, autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', oninput: change });
      input.value = now;
    }
    const element = row(name, titled(name), input, say(`about_${short(name)}`), limitsText(name));
    rows.set(name, element);
    return element;
  }

  /** Connections, or streams in one: the two cannot be set together. */
  function shareSwitch() {
    return make('fieldset', { class: 'switch' }, make('legend', { class: 'hint', text: say('share') }), ...SHARED.map((name) => {
      const radio = make('input', { type: 'radio', name: 'share', value: name, onchange: () => {
        state.shared = name;
        refresh();
      } });
      radio.checked = state.shared === name;
      return make('label', {}, radio, make('span', { text: say(`set_${short(name)}`) }));
    }));
  }

  const packetNote = make('p', { class: 'hint', text: say('packetOnly') });
  const shareNote = make('p', { class: 'hint', text: say('shareOther') });
  const unlimitedNote = make('p', { class: 'hint', text: say('unlimited') });

  function drawBody() {
    for (const name of rows.keys()) lines.delete(name);
    rows.clear();
    const known = settingsOf(state.base);
    const groups = GROUPS.map(([title, names]) => [title, names.filter((name) => known.includes(name))]).filter(([, names]) => names.length);
    body.replaceChildren(
      ...(known.length ? [] : [make('p', { class: 'hint', text: say('noSettings') })]),
      ...groups.flatMap(([title, names]) => [
        make('h2', { text: say(title) }),
        ...(title === 'groupConnections' ? [shareSwitch()] : []),
        ...names.filter((name) => name !== CONCURRENCY).flatMap((name) => (name === CONNECTIONS ? [...SHARED.map(settingField), shareNote] : [settingField(name)])),
        ...(title === 'groupTransport' && known.includes(POST[0]) ? [packetNote] : []),
        ...(title === 'groupConnections' ? [unlimitedNote] : []),
      ]),
      make('h2', { text: `🔒 ${say('locked')}` }),
      make('p', { text: lockedOf(state.base).map((name) => say(`locked_${name}`)).join(', ') }),
      make('p', { class: 'hint', text: say('lockedWhy') }));
  }

  // ── a link or a JSON ──────────────────────────────────────────────────────

  function importField() {
    const input = make('textarea', { autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false' });
    const found = make('div', { role: 'status' });
    const listed = (title, items) => (items.length ? [make('p', { class: 'part', text: title }), make('ul', { class: 'names' }, ...items.map((text) => make('li', { text })))] : []);
    const named = (title, names) => (names.length
      ? [make('p', { class: 'part', text: title }), make('p', { class: 'hint wrap', text: names.slice(0, NAMES_SHOWN).join(', ') + (names.length > NAMES_SHOWN ? '…' : '') })] : []);
    const read = () => {
      try {
        const said = readImport(input.value, state.limits);
        takeImport(state, said);
        // It was somebody's access; nothing of it is kept but the settings.
        input.value = '';
        const taken = Object.entries(said.settings).map(([name, value]) => `${titled(name)}: ${value === true ? say('yes') : value}`);
        found.replaceChildren(
          ...listed(say('importTaken'), taken.length ? taken : [say('importUsual')]),
          ...listed(say('importRefused'), said.refused.map(([name, code, params]) => `${titled(name)}. ${say(`problem_${code}`, params)}`)),
          ...named(say('importSkipped'), said.skipped), ...named(say('importUnsupported'), said.unsupported));
        if (base) base.value = state.base;
        drawBody();
        refresh();
      } catch (error) {
        const key = `import_${error.message}`;
        found.replaceChildren(make('p', { class: 'problem', text: say(key in STRINGS.en ? key : 'import_unreadable', error.params) }));
      }
    };
    return make('details', {}, make('summary', { text: say('import') }),
      make('label', { class: 'field' }, say('importHint'), input),
      make('button', { type: 'button', class: 'wide plain', text: say('importRead'), onclick: read }), found);
  }

  // ── the form ──────────────────────────────────────────────────────────────

  const shown = make('p', { class: 'shown' });
  const base = state.code ? null : options(make('select', { onchange: () => {
    setBase(state, base.value);
    drawBody();
    refresh();
  } }), Object.keys(MEMBERS).map((member) => [member, say(member)]), state.base);

  function field(name, label, input, ...about) {
    input.value = state[name];
    input.addEventListener('input', () => {
      state[name] = input.value;
      refresh();
    });
    return row(name, label, input, ...about);
  }

  function refresh() {
    const problems = typeProblemsOf(state, RESERVED);
    for (const [where, [line, input]] of lines) {
      const found = problems.find((problem) => problem.where === where);
      line.textContent = found ? say(`problem_${found.code}`, found.params) : '';
      input.setAttribute('aria-invalid', String(Boolean(found)));
    }
    const active = activeOf(state);
    for (const [name, element] of rows) {
      element.hidden = !active.includes(name);
      const input = lines.get(name)[1];
      if (input.type === 'text') input.placeholder = say('usual', { what: usual(name) });
    }
    const hidden = leftOut(state);
    packetNote.hidden = !hidden.some((name) => POST.includes(name));
    shareNote.hidden = !hidden.some((name) => SHARED.includes(name));
    unlimitedNote.hidden = !limitsConnections(state);
    shown.textContent = typePreviewOf(state).map((name) => name || '—').join(' · ');
    under.refresh(problems);
  }

  const plain = { type: 'text', autocomplete: 'off', spellcheck: 'false' };
  drawBody();
  page.replaceChildren(
    field('name', say('name'), make('input', plain)),
    base ? make('div', { class: 'setting' }, make('label', { class: 'field' }, say('base'), base), make('p', { class: 'hint', text: say('baseNew') }))
      : make('div', { class: 'setting' }, make('p', { class: 'field', text: say('base') }), make('p', { text: say(state.base) }), make('p', { class: 'hint', text: say('baseStays') })),
    field('access', say('access'), options(make('select'), ['admins', 'approved'].map((who) => [who, say(who)]), state.access)),
    field('text', say('clientName'), withChips(state, make('input', { ...plain, autocapitalize: 'off' })), say('clientNameHint')),
    shown,
    ...(!state.code || settingsOf(state.base).length ? [importField()] : []),
    body, ...under.parts);
  refresh();
}
