// What the editor knows of a template (docs/miniapp.md), without the page: reading the address,
// the checks while typing, the names in the client, and the text that goes back to the bot.
//
// That text is the document of «📝 Редактировать текстом» (services/template_document.py): the bot
// reads it with the same reader and checks it again. The checks here only save a round trip.
// miniapp/tests/samples.json holds what both sides must agree on; tests on both sides read it.

import { inflateRaw } from './inflate.js';

export const PROTOCOL = 1;
export const SEND_MAX = 4096; // Telegram.WebApp.sendData
export const NAME_MAX = 40;
export const MEMBERS_MAX = 40;
export const NAME_TEMPLATE_MAX = 120;
export const RENDERED_MAX = 64;
export const FRAGMENT_MAX = 256;
export const DESCRIPTION_MAX = 500;
const RAND = 'k3x9p2m7q4w8';
const RAND_DEFAULT = 5;

// member → how the document writes it, its protocol, its profile, the sample label, its circle
export const MEMBERS = {
  xray_tcp: { word: 'vless', proto: 'VLESS', profile: '', label: 'xray_tcp', mark: '🟢' },
  hysteria2: { word: 'hysteria2', proto: 'HY2', profile: '', label: 'hy2', mark: '🟢' },
  xray_http_base: { word: 'xhttp-base', proto: 'XHTTP', profile: 'base', label: 'xray_http_base', mark: '🟡' },
  xray_http_multi: { word: 'xhttp-multi', proto: 'XHTTP', profile: 'multi', label: 'xray_http_multi', mark: '🟠' },
  xray_http_antisib: { word: 'xhttp-antisib', proto: 'XHTTP', profile: 'antisib', label: 'xray_http_antisib', mark: '🔴' },
};
// A route of several relays → the place it takes them from (null: any).
export const GROUPS = { relays: null, 'relays:internal': 'internal', 'relays:external': 'external' };
export const BUILTIN = ['flag', 'rand', 'proto', 'profile', 'route', 'relay', 'mark', 'n', 'label'];
const ACCESS = { approved: 'everybody', admins: 'admins' };

const characters = (text) => [...text].length;
export const byteLength = (text) => new TextEncoder().encode(text).length;

// ── the address ─────────────────────────────────────────────────────────────

/** The template in the page's address, `#t=<base64url of raw DEFLATE of JSON>`. Telegram puts its own
 * parameters behind it, after `&` or `?`. An Error('empty' | 'damaged' | 'protocol') when it is not there. */
export function readAddress(hash) {
  const found = /^#t=([A-Za-z0-9_-]+)(?:[&?#]|$)/.exec(hash);
  if (!found) throw new Error('empty');
  let said;
  try {
    const packed = atob(found[1].replace(/-/g, '+').replace(/_/g, '/'));
    const bytes = inflateRaw(Uint8Array.from(packed, (ch) => ch.charCodeAt(0)));
    said = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
  } catch {
    throw new Error('damaged');
  }
  if (!said || said.p !== PROTOCOL) throw new Error('protocol');
  return stateOf(said);
}

/** The compact form of the address → the state the page works with. */
export function stateOf(said) {
  return {
    language: said.l === 'en' ? 'en' : 'ru',
    id: said.i,
    version: said.v,
    name: said.n,
    kind: said.k,
    access: said.a,
    description: said.d,
    descriptionEn: said.e,
    members: said.m.map(([member, route, name]) => ({ member, route, name: name || '' })),
    relays: said.r.map(([name, marker, place, served]) => ({ name, marker, place, served: Boolean(served) })),
    flag: said.f,
    placeholders: said.h.map(([name, value, servers]) => ({ name, value, servers: servers || {} })),
    needsMembers: Boolean(said.u),
  };
}

// ── the text back ───────────────────────────────────────────────────────────

function described(head, text) {
  const [first, ...rest] = text.replace(/\r\n?/g, '\n').trim().split('\n');
  return [`${head}: ${first}`.trimEnd(), ...rest.map((line) => (line.trim() ? `  ${line}` : ''))];
}

/** The document. The comment of the first line names the template: the bot needs it when it was
 * restarted meanwhile and does not remember which one was open. */
export function documentOf(state) {
  return [
    `# id: ${state.id}`,
    `name: ${state.name.split(/\s+/).filter(Boolean).join(' ')}`,
    ...(state.version ? [`version: ${state.version}`] : []),
    `style: ${state.kind}`,
    `access: ${ACCESS[state.access]}`,
    ...described('description ru', state.description),
    ...described('description en', state.descriptionEn),
    '',
    ...state.members.map((m) => [MEMBERS[m.member].word, m.route, ...(m.name.trim() ? [m.name.trim()] : [])].join('|')),
  ].join('\n');
}

// ── names in the client ─────────────────────────────────────────────────────

/** The keys the template asks for, in the order of the subscription (services/key_templates.expand). */
export function slotsOf(state) {
  const served = state.relays.filter((relay) => relay.served);
  const out = [];
  const seen = new Set();
  const placed = new Set();
  const add = ({ member, name }, relay, from) => {
    const slot = `${member}@${relay || 'main'}`;
    if (!seen.has(slot)) {
      seen.add(slot);
      out.push({ slot, member, relay, name, from });
    }
  };
  state.members.forEach((m, from) => {
    if (m.route in GROUPS) {
      if (placed.has(m.route)) return;
      placed.add(m.route);
      for (const relay of served) {
        if (GROUPS[m.route] !== null && relay.place !== GROUPS[m.route]) continue;
        state.members.forEach((same, i) => {
          if (same.route === m.route) add(same, relay.name, i);
        });
      }
    } else if (m.route === 'direct') {
      add(m, null, from);
    } else if (served.some((relay) => `relay:${relay.name}` === m.route)) {
      add(m, m.route.slice('relay:'.length), from);
    }
  });
  return out;
}

const markerOf = (state, relay) => {
  const found = state.relays.find((one) => one.name === relay);
  return found ? found.marker : relay || '';
};

/** The name of the style (services/key_naming.style_display_name). */
function styleName(state, member, relay) {
  const label = `${MEMBERS[member].label}_${RAND.slice(0, 5)}`;
  let tail = state.kind === 'extended' ? MEMBERS[member].mark : state.flag;
  if (state.kind === 'basic' && member === 'hysteria2') tail += '(alt.)';
  if (relay) return `${label}_${markerOf(state, relay)}${tail}`;
  return tail ? `${label}_${tail}` : label;
}

/** A name template with its placeholders filled in (services/key_templates.render_name). */
export function render(state, text, member, relay, n) {
  const one = MEMBERS[member];
  const known = {
    rand: RAND.slice(0, RAND_DEFAULT), proto: one.proto, profile: one.profile, route: relay || 'main',
    relay: relay ? markerOf(state, relay) : '', flag: state.flag, mark: one.mark, n: String(n),
    label: `${one.label}_${RAND.slice(0, 5)}`,
  };
  return text.replace(/\{([^{}]*)\}/g, (_, word) => {
    const rand = /^rand:(\d{1,2})$/.exec(word);
    if (rand) return RAND.slice(0, Math.max(1, Math.min(RAND.length, Number(rand[1]))));
    if (Object.hasOwn(known, word)) return known[word];
    const own = state.placeholders.find((ph) => ph.name === word);
    if (!own) return '';
    const server = relay || 'main';
    return Object.hasOwn(own.servers, server) ? own.servers[server] : own.value;
  }).trim();
}

/** What a person sees, one name per key of the subscription; *from*: the number of its line in the list. */
export function previewOf(state) {
  return slotsOf(state).map((one, i) => ({
    slot: one.slot,
    from: one.from,
    name: one.name.trim() ? render(state, one.name.trim(), one.member, one.relay, i + 1) : styleName(state, one.member, one.relay),
  }));
}

// ── checks ──────────────────────────────────────────────────────────────────

function percentEncoded(text) {
  let size = 0;
  for (const byte of new TextEncoder().encode(text)) size += /[A-Za-z0-9_.~/-]/.test(String.fromCharCode(byte)) ? 1 : 3;
  return size;
}

function nameProblem(state, m) {
  const text = m.name.trim();
  if (!text) return null;
  if (characters(text) > NAME_TEMPLATE_MAX) return ['name_long', { max: NAME_TEMPLATE_MAX }];
  const left = text.replace(/\{[^{}]*\}/g, '');
  if (/[{}]/.test(left)) return ['braces', {}];
  for (const [, word] of text.matchAll(/\{([^{}]*)\}/g)) {
    const rand = /^rand:(\d{1,2})$/.exec(word);
    if (rand) {
      if (Number(rand[1]) < 1 || Number(rand[1]) > RAND.length) return ['rand', { max: RAND.length }];
    } else if (!BUILTIN.includes(word) && !state.placeholders.some((ph) => ph.name === word)) {
      return ['unknown', { name: word }];
    }
  }
  let servers = [null];
  if (m.route in GROUPS) servers = state.relays.length ? state.relays.map((relay) => relay.name) : [null];
  else if (m.route !== 'direct') servers = [m.route.slice('relay:'.length)];
  for (const relay of servers) {
    const shown = render(state, text, m.member, relay, 99);
    if (!shown) return ['renders_empty', {}];
    if (characters(shown) > RENDERED_MAX) return ['renders_long', { max: RENDERED_MAX, got: characters(shown) }];
    if (percentEncoded(shown) > FRAGMENT_MAX) return ['renders_bytes', { max: FRAGMENT_MAX }];
  }
  return null;
}

/** What is wrong: `{where, code, params}`; *where*: a field's name, or the number of a key. The bot
 * checks everything again and knows more (names of other templates, the length of the whole screen). */
export function problemsOf(state) {
  const out = [];
  const wrong = (where, code, params = {}) => out.push({ where, code, params });
  const name = state.name.split(/\s+/).filter(Boolean).join(' ');
  if (!name || characters(name) > NAME_MAX) wrong('name', 'title', { max: NAME_MAX });
  for (const [where, text] of [['description', state.description], ['descriptionEn', state.descriptionEn]]) {
    // Marks are not counted by the bot, so only a text that is too long even without them is wrong here.
    const seen = characters(text.trim().replace(/\]\([^)\s]*\)/g, '').replace(/[*_[\]\\]/g, ''));
    if (seen > DESCRIPTION_MAX) wrong(where, 'description', { max: DESCRIPTION_MAX, got: seen });
  }
  if (!state.members.length && state.needsMembers) wrong(null, 'no_members');
  if (state.members.length > MEMBERS_MAX) wrong(null, 'many', { max: MEMBERS_MAX });
  const seen = new Set();
  state.members.forEach((m, i) => {
    const slot = `${m.member}|${m.route}`;
    if (seen.has(slot)) {
      wrong(i, 'twice');
      return;
    }
    seen.add(slot);
    if (m.route.startsWith('relay:') && !state.relays.some((relay) => `relay:${relay.name}` === m.route)) {
      wrong(i, 'route', { route: m.route });
      return;
    }
    const problem = nameProblem(state, m);
    if (problem) wrong(i, ...problem);
  });
  return out;
}

/** The first key and route that are not in the list yet, for «add». */
export function nextMember(state) {
  const routes = ['direct', ...state.relays.map((relay) => `relay:${relay.name}`), ...Object.keys(GROUPS)];
  for (const route of routes) {
    for (const member of Object.keys(MEMBERS)) {
      if (!state.members.some((m) => m.member === member && m.route === route)) return { member, route, name: '' };
    }
  }
  return { member: 'xray_tcp', route: 'direct', name: '' };
}
