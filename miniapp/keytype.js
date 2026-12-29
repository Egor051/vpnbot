// What the form of a key type of the admin's own knows (docs/key-types.md), without the page: its
// settings and what they may be, the checks while typing, somebody's link or JSON, and the text that
// goes back to the bot.
//
// The bot has the same in services/key_types.py, key_type_import.py and key_type_document.py, reads the
// text with the reader of «📝 Редактировать текстом» and checks it again. miniapp/tests/samples.json
// holds what both sides must agree on; tests on both sides read it.
//
// A link is somebody's access. Nothing of it but the client's settings leaves readImport(): the fields
// it left out are named, their values are not, and an error says a code alone.

import { ACCESS, ALL, MEMBERS, byteLength, characters, nameProblem, oneLine, render, serversOf, surroundings } from './core.js';

export const TYPE_NAME_MAX = 32;
export const SPIDER_X_MAX = 128;
export const IMPORT_MAX = 16 * 1024;
export const DEPTH_MAX = 12;

const XMUX = 'xmux.';
export const CONNECTIONS = `${XMUX}maxConnections`;
export const CONCURRENCY = `${XMUX}maxConcurrency`;
const POST_BYTES = 'scMaxEachPostBytes';
const POST_INTERVAL = 'scMinPostsIntervalMs';
const PADDING = 'xPaddingBytes';

// Every setting there is, in the order it is written: `word` (one of `words`), `path`, `flag`, `range`
// (a number or «a-b») or `number`.
export const SETTINGS = {
  fingerprint: { kind: 'word', words: ['firefox', 'chrome', 'safari', 'ios', 'android', 'edge', '360', 'qq', 'random', 'randomized'] },
  spiderX: { kind: 'path' },
  mode: { kind: 'word', words: ['auto', 'stream-one', 'stream-up', 'packet-up'] },
  [PADDING]: { kind: 'range', low: 1, high: 65535 },
  noGRPCHeader: { kind: 'flag' },
  [POST_BYTES]: { kind: 'range', low: 10000, high: 100000000 },
  [POST_INTERVAL]: { kind: 'range', low: 1, high: 1000 },
  [CONNECTIONS]: { kind: 'range', low: 1, high: 16 },
  [CONCURRENCY]: { kind: 'range', low: 1, high: 128 },
  [`${XMUX}cMaxReuseTimes`]: { kind: 'range', low: 1, high: 10000 },
  [`${XMUX}hMaxRequestTimes`]: { kind: 'range', low: 1, high: 100000 },
  [`${XMUX}hMaxReusableSecs`]: { kind: 'range', low: 10, high: 86400 },
  [`${XMUX}hKeepAlivePeriod`]: { kind: 'number', low: 0, high: 3600 },
};
const NAMES = Object.keys(SETTINGS);
const isXmux = (name) => name.startsWith(XMUX);

/** The settings a type on `base` has: none for Hysteria2, its link has no such. */
export function settingsOf(base) {
  if (base === 'xray_tcp') return ['fingerprint', 'spiderX'];
  return base.startsWith('xray_http_') ? NAMES : [];
}

/** What the server decides, as the form names it. Their values are not on the page. */
export function lockedOf(base) {
  if (base === 'hysteria2') return ['address', 'port', 'sni'];
  return ['address', 'port', 'sni', 'pbk', 'short_id', base === 'xray_tcp' ? 'flow' : 'path'];
}

// ── the state ───────────────────────────────────────────────────────────────

const empty = (name) => (SETTINGS[name].kind === 'flag' ? false : '');
const written = (name, value) => (value === undefined || value === null ? empty(name) : typeof value === 'boolean' ? value : String(value));

/** The compact form of a type → the state its form works with. Every setting has a value here, '' or
 * false when it is «as usual», the hidden ones too. */
export function typeStateOf(said) {
  const values = Object.fromEntries(NAMES.map((name) => [name, written(name, said.s[name])]));
  const [modes, post, low, high] = said.z;
  return {
    ...surroundings(said),
    single: true,
    code: said.c, // '' — a new one
    version: said.v,
    name: said.n,
    base: said.b,
    access: said.a,
    text: said.x,
    values,
    shared: values[CONCURRENCY] && !values[CONNECTIONS] ? CONCURRENCY : CONNECTIONS,
    limits: { modes, post, padding: [low, high] },
    usualMode: said.y,
    usual: said.g, // base → what a new type on it starts from
    taken: said.t, // the names of the other types
  };
}

/** Another base of a new type. What the old one brought goes with it; what was typed stays. */
export function setBase(state, base) {
  const [was, now] = [state.usual[state.base] || {}, state.usual[base] || {}];
  for (const name of NAMES) {
    if (state.values[name] === written(name, was[name])) state.values[name] = written(name, now[name]);
  }
  state.base = base;
  if (Boolean(state.values[CONNECTIONS]) !== Boolean(state.values[CONCURRENCY])) {
    state.shared = state.values[CONCURRENCY] ? CONCURRENCY : CONNECTIONS;
  }
}

/** The settings that count now: a POST has a size in packet-up only, and of the two ways to share
 * connections there is one. The others keep their values in the state and are not in the text. */
export function activeOf(state) {
  const packets = (state.values.mode || state.usualMode) === 'packet-up';
  return settingsOf(state.base).filter((name) => {
    if (name === POST_BYTES || name === POST_INTERVAL) return packets;
    return (name !== CONNECTIONS && name !== CONCURRENCY) || name === state.shared;
  });
}

/** The settings with a value that the text leaves out. */
export const leftOut = (state) => {
  const active = activeOf(state);
  return settingsOf(state.base).filter((name) => state.values[name] && !active.includes(name));
};

/** Whether the client's own xmux values are off: one of them is set. */
export const limitsConnections = (state) => activeOf(state).some((name) => isXmux(name) && state.values[name]);

// ── values ──────────────────────────────────────────────────────────────────

/** A value was refused: `code` — why, `params` — what there may be instead. */
class Refused extends Error {
  constructor(code, params = {}) {
    super(code);
    this.params = params;
  }
}

const RANGE = /^(\d{1,9})(?:\s*[-–]\s*(\d{1,9}))?$/;
const ends = (value) => {
  const [first, last] = String(value).split('-');
  return [Number(first), Number(last ?? first)];
};

/** A value of a config or of a field as it is stored; null — «as usual» (services/key_types.canonical). */
export function canonical(name, value) {
  const { kind, words, low, high } = SETTINGS[name];
  if (value === null || value === undefined || value === '') return null;
  const wrong = () => new Refused(kind, { word: { known: (words || []).join(', ') }, path: { max: SPIDER_X_MAX }, flag: {} }[kind] || { low, high });
  if (kind === 'flag') {
    if (typeof value !== 'boolean') throw wrong();
    return value || null;
  }
  if (typeof value !== 'string' && !Number.isInteger(value)) throw wrong();
  const text = String(value).trim();
  if (kind === 'word') {
    const word = text.toLowerCase();
    if (!words.includes(word)) throw wrong();
    return word;
  }
  if (kind === 'path') {
    if (!text.startsWith('/') || characters(text) > SPIDER_X_MAX || /[\u0000-\u001f\u007f]/.test(text)) throw wrong();
    return text;
  }
  const found = RANGE.exec(text);
  if (!found || (found[2] !== undefined && kind === 'number')) throw wrong();
  const [from, to] = [Number(found[1]), Number(found[2] ?? found[1])];
  if (from > to || from < low || to > high) throw wrong();
  return from === to ? from : `${from}-${to}`;
}

/** Every value as it is stored, and [the setting, the code, its params] for each one that cannot be. */
function readValues(names, said) {
  const values = {};
  const problems = [];
  for (const name of names) {
    try {
      const value = canonical(name, said[name]);
      if (value !== null) values[name] = value;
    } catch (error) {
      if (!(error instanceof Refused)) throw error;
      problems.push([name, error.message, error.params]);
    }
  }
  return [values, problems];
}

/** What our server would refuse (services/key_types.check_settings). */
function serverProblems(values, limits) {
  const out = [];
  if ('mode' in values && !limits.modes.includes(values.mode)) out.push(['mode', 'mode_server', { known: limits.modes.join(', ') }]);
  if (POST_BYTES in values && ends(values[POST_BYTES])[1] > limits.post) out.push([POST_BYTES, 'post_server', { high: limits.post }]);
  if (PADDING in values) {
    const [low, high] = ends(values[PADDING]);
    const [least, most] = limits.padding;
    if (low < least || high > most) out.push([PADDING, 'padding_server', { low: least, high: most }]);
  }
  if (CONNECTIONS in values && CONCURRENCY in values) out.push([CONCURRENCY, 'xmux_both', {}]);
  return out;
}

/** What a number of the setting may be on this server. */
export function boundsOf(name, limits) {
  if (name === PADDING) return limits.padding;
  return [SETTINGS[name].low, name === POST_BYTES ? limits.post : SETTINGS[name].high];
}

// ── a name in the client ────────────────────────────────────────────────────

/** The type as core.js sees one: the names are filled in by the same rules as in a template. */
const inTemplate = (state) => ({ ...state, types: [{ code: state.code, name: oneLine(state.name), base: state.base, text: '' }] });
const memberOf = (state) => `own:${state.code}`;

/** The names of its keys on main and on every relay in subscriptions; none while they go by the style. */
export function typePreviewOf(state) {
  const text = state.text.trim();
  return text ? serversOf(state, ALL).map((relay) => render(inTemplate(state), text, memberOf(state), relay, 1)) : [];
}

// ── checks ──────────────────────────────────────────────────────────────────

const typed = (state, name) => (typeof state.values[name] === 'string' ? state.values[name].trim() : state.values[name]);

/** What is wrong: `{where, code, params}`, *where*: `name`, `text` (the name in the client) or a setting.
 * *reserved*: what the factory key types are called. */
export function typeProblemsOf(state, reserved = []) {
  const out = [];
  const wrong = (where, code, params = {}) => out.push({ where, code, params });
  const name = oneLine(state.name);
  const same = (other) => other.toLowerCase() === name.toLowerCase();
  if (!name || characters(name) > TYPE_NAME_MAX) wrong('name', 'type_name', { max: TYPE_NAME_MAX });
  else if ([...state.taken, ...reserved, ...Object.values(MEMBERS).flatMap(({ word, old }) => [word, old])].some(same)) wrong('name', 'type_taken');
  const names = activeOf(state);
  const [values, problems] = readValues(names, Object.fromEntries(names.map((one) => [one, typed(state, one)])));
  for (const problem of [...problems, ...serverProblems(values, state.limits)]) wrong(...problem);
  const found = nameProblem(inTemplate(state), { member: memberOf(state), route: ALL, name: state.text });
  if (found) wrong('text', ...found);
  return out;
}

// ── the text back ───────────────────────────────────────────────────────────

/** A setting as the text has it. A value that cannot be stays as it was typed. */
function settingWord(state, name) {
  const value = typed(state, name);
  if (typeof value === 'boolean') return value ? 'yes' : '';
  try {
    return String(canonical(name, value) ?? '');
  } catch {
    return value;
  }
}

/** The document of «📝 Редактировать текстом» (services/key_type_document.py). Its first line is a comment
 * with the type's code, for a bot that was restarted meanwhile. */
export function typeDocumentOf(state) {
  const names = settingsOf(state.base);
  const active = activeOf(state);
  return [
    `# type: ${state.code || 'new'}`,
    `type: ${oneLine(state.name)}`,
    ...(state.version ? [`version: ${state.version}`] : []),
    `base: ${MEMBERS[state.base].word}`,
    `access: ${ACCESS[state.access]}`,
    `name in the client: ${state.text.trim()}`.trimEnd(),
    ...(names.length ? [''] : []),
    ...names.map((name) => `${name}: ${active.includes(name) ? settingWord(state, name) : ''}`.trimEnd()),
  ].join('\n');
}

// ── somebody's link or JSON ─────────────────────────────────────────────────

const PARAMS_MAX = 64;
const SHOWN_MAX = 40;
const TCP = ['tcp', 'raw'];
const XHTTP = ['xhttp', 'splithttp'];
const XHTTP_KEYS = ['xhttpSettings', 'splithttpSettings'];
const TCP_KEYS = ['tcpSettings', 'rawSettings'];
const SECURITY_KEYS = ['realitySettings', 'tlsSettings'];
const STREAM_KEYS = ['network', 'security', ...SECURITY_KEYS, ...XHTTP_KEYS, ...TCP_KEYS];
const EXTRA_FIELDS = [PADDING, 'noGRPCHeader', POST_BYTES, POST_INTERVAL];
const XHTTP_OWN = ['host', 'path', 'mode'];
// What our own server says to a client; anything else unknown would need a server set up for it.
const SERVER_FIELDS = new Set([
  'address', 'port', 'id', 'uuid', 'flow', 'encryption', 'network', 'type', 'security', 'servername', 'sni', 'publickey',
  'password', 'pbk', 'shortid', 'sid', 'path', 'host', 'alpn', 'show', 'headertype', 'name', 'tag', 'protocol', 'pqv', 'mldsa65verify',
]);

const isObject = (value) => typeof value === 'object' && value !== null && !Array.isArray(value);
const inside = (value) => (isObject(value) ? value : {});
const has = (value, name) => Object.hasOwn(value, name);

/** The name of somebody's field as it is shown: a word, not a text. */
function shown(name) {
  const plain = [...name].filter((ch) => ch === ' ' || !/[\p{C}\p{Z}]/u.test(ch));
  return plain.length <= SHOWN_MAX ? plain.join('') : `${plain.slice(0, SHOWN_MAX - 1).join('')}…`;
}

class Found {
  base = '';

  values = {};

  states = new Set();

  skipped = [];

  unsupported = [];

  left(names) {
    for (const name of names) {
      const into = SERVER_FIELDS.has(name.toLowerCase()) ? this.skipped : this.unsupported;
      if (into.length < PARAMS_MAX && !into.includes(shown(name))) into.push(shown(name));
    }
  }

  /** `extra` states all of its fields: one that is not there is the client's own. */
  readExtra(extra) {
    this.base = 'xray_http_base';
    for (const name of NAMES) if (EXTRA_FIELDS.includes(name) || isXmux(name)) this.states.add(name);
    for (const [name, value] of Object.entries(extra)) {
      if (EXTRA_FIELDS.includes(name)) this.values[name] = value;
      else if (name === 'xmux' && isObject(value)) {
        for (const [inner, amount] of Object.entries(value)) {
          const setting = XMUX + inner;
          if (!has(SETTINGS, setting)) this.left([setting]);
          // 0 is «no limit», which is what a field that is not there means next to the others.
          else this.values[setting] = SETTINGS[setting].low > 0 && ['0', '0-0'].includes(String(amount).trim()) ? null : amount;
        }
      } else this.left([name]);
    }
  }

  /** `xhttpSettings`: Xray reads `extra`, when there is one, INSTEAD of everything next to it but the
   * host, the path and the mode. */
  readXhttp(settings) {
    const { extra, mode, ...said } = settings;
    if (isObject(extra)) {
      this.left(Object.keys(said).filter((name) => !EXTRA_FIELDS.includes(name) && name !== 'xmux'));
      this.readExtra(extra);
    } else {
      this.left(Object.keys(said).filter((name) => XHTTP_OWN.includes(name)));
      this.readExtra(Object.fromEntries(Object.entries(said).filter(([name]) => !XHTTP_OWN.includes(name))));
    }
    this.states.add('mode');
    this.values.mode = mode;
  }

  readStream(stream) {
    const network = String(stream.network || 'tcp').toLowerCase();
    if (XHTTP.includes(network)) this.readXhttp(inside(stream[XHTTP_KEYS.find((key) => has(stream, key))]));
    else if (TCP.includes(network)) this.base = 'xray_tcp';
    else throw new Refused('transport');
    this.states.add('fingerprint').add('spiderX');
    for (const [name, value] of Object.entries(stream)) {
      if (SECURITY_KEYS.includes(name)) {
        for (const [key, one] of Object.entries(inside(value))) {
          if (key === 'fingerprint' || key === 'spiderX') this.values[key] = one;
          else this.left([key]);
        }
      } else if (TCP_KEYS.includes(name)) this.left(Object.keys(inside(value)));
      else if (!XHTTP_KEYS.includes(name)) this.left([name]);
    }
  }

  /** Whichever part of a config it is. */
  readConfig(data) {
    if (isObject(data.streamSettings)) {
      this.left(Object.keys(data).filter((name) => name !== 'streamSettings' && name !== 'settings'));
      if (has(data, 'settings')) this.left(['address', 'port', 'id', 'flow', 'encryption']);
      this.readStream(data.streamSettings);
    } else if (['extra', ...XHTTP_OWN].some((name) => has(data, name))) {
      this.readXhttp(data);
      if (!XHTTP_OWN.some((name) => has(data, name))) this.states.delete('mode'); // `extra` alone has no say about it
    } else if (STREAM_KEYS.some((name) => has(data, name))) {
      this.readStream(!has(data, 'network') && XHTTP_KEYS.some((name) => has(data, name)) ? { ...data, network: 'xhttp' } : data);
    } else if (has(data, 'xmux') || EXTRA_FIELDS.some((name) => has(data, name))) this.readExtra(data);
    else throw new Refused('unknown');
  }

  readLink(text) {
    const link = text.slice('vless://'.length).split('#')[0];
    const [address, ...query] = link.split('?');
    const host = address.split('/')[0];
    if (!host.includes('@') || host.includes('[') !== host.includes(']') || query.join('?').split('&').length > PARAMS_MAX) {
      throw new Refused('unreadable');
    }
    const params = new Map([...new URLSearchParams(query.join('?'))].filter(([, value]) => value !== ''));
    const network = (params.get('type') || 'tcp').toLowerCase();
    if (XHTTP.includes(network)) {
      this.readExtra((params.get('extra') || '').trim() ? readJson(params.get('extra')) : {});
      this.states.add('mode');
      this.values.mode = params.get('mode');
    } else if (TCP.includes(network)) this.base = 'xray_tcp';
    else throw new Refused('transport');
    this.states.add('fingerprint').add('spiderX');
    this.values.fingerprint = params.get('fp');
    this.values.spiderX = params.get('spx');
    const ours = ['fp', 'spx', ...(XHTTP.includes(network) ? ['mode', 'extra'] : [])];
    this.left(['address', 'port', 'uuid', ...[...params.keys()].filter((name) => !ours.includes(name))]);
  }
}

/** How deep the brackets go, those in strings aside. */
function depthOf(text) {
  let [deepest, depth, quoted, escaped] = [0, 0, false, false];
  for (const ch of text) {
    if (quoted) {
      if (escaped) escaped = false;
      else if (ch === '\\') escaped = true;
      else if (ch === '"') quoted = false;
    } else if (ch === '"') quoted = true;
    else if (ch === '[' || ch === '{') {
      depth += 1;
      deepest = Math.max(deepest, depth);
    } else if (ch === ']' || ch === '}') depth -= 1;
  }
  return deepest;
}

function readJson(text) {
  if (depthOf(text) > DEPTH_MAX) throw new Refused('deep');
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    throw new Refused('unreadable'); // the error of a parser quotes the text
  }
  if (!isObject(data)) throw new Refused('unreadable');
  return data;
}

/** The client's settings in a `vless://` link or in the JSON of an Xray config (services/key_type_import.py):
 * `{base, settings, states, skipped, unsupported, refused}`. *states*: every setting it has a say about —
 * one of them that is not in *settings* is «as usual» there. An Error whose message is a code:
 * `size`, `one`, `unreadable`, `deep`, `transport`, `unknown`. */
export function readImport(input, limits) {
  const text = input.trim();
  if (byteLength(text) > IMPORT_MAX) throw new Refused('size', { max: IMPORT_MAX / 1024 });
  const found = new Found();
  if (text.slice(0, 8).toLowerCase() === 'vless://') {
    // The name after «#» may have spaces in it; another line is another link.
    if (/[\n\r]/.test(text) || /\s/.test(text.split('#')[0])) throw new Refused('one');
    found.readLink(text);
  } else if (text.startsWith('{')) found.readConfig(readJson(text));
  else throw new Refused('unknown');
  const known = settingsOf(found.base);
  const [settings, refused] = readValues(known, found.values);
  for (const problem of serverProblems(settings, limits)) {
    delete settings[problem[0]];
    refused.push(problem);
  }
  return { base: found.base, settings, states: known.filter((name) => found.states.has(name)), skipped: found.skipped, unsupported: found.unsupported, refused };
}

/** The settings of a link in the form: what it has a say about is as it says, the rest stays. A type that
 * exists keeps its base: an Error('base') when the link is of another kind. */
export function takeImport(state, found) {
  if (settingsOf(state.base).length !== settingsOf(found.base).length) {
    if (state.code) throw new Refused('base');
    setBase(state, found.base);
  }
  for (const name of found.states) state.values[name] = written(name, found.settings[name]);
  if (found.states.includes(CONNECTIONS)) state.shared = has(found.settings, CONCURRENCY) ? CONCURRENCY : CONNECTIONS;
}
