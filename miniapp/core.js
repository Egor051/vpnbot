// What the editor knows of a template (docs/miniapp.md), without the page: reading the address,
// the checks while typing, the names in the client, and the text that goes back to the bot.
//
// That text is the document of «📝 Редактировать текстом» (services/template_document.py): the bot
// reads it with the same reader and checks it again. The checks here only save a round trip.
// miniapp/tests/samples.json holds what both sides must agree on; tests on both sides read it.
//
// The page is published from main before the bots are updated, so it speaks every protocol of
// miniapp.json: the bot says which one is its own, and gets back only what it can read.
//   1 (v3.9.0) — no order, no «all servers», no list of servers, the keys under their short words;
//   2 — all of these;
//   3 — the key types of the admin's own, `own:<code>`, and the placeholder {type};
//   4 — the form of such a type (keytype.js), `w: 'type'`; a template is as it was.

import { inflateRaw } from './inflate.js';

export const PROTOCOL = 4;
export const PROTOCOLS = [1, 2, 3, 4];
export const SEND_MAX = 4096; // Telegram.WebApp.sendData
export const NAME_MAX = 40;
export const MEMBERS_MAX = 40;
export const NAME_TEMPLATE_MAX = 120;
export const RENDERED_MAX = 64;
export const FRAGMENT_MAX = 256;
export const DESCRIPTION_MAX = 500;
const RAND = 'k3x9p2m7q4w8';
const RAND_DEFAULT = 5;

// member → how the document writes it (and for protocol 1), its protocol, its profile, the sample label, its circle
export const MEMBERS = {
  xray_tcp: { word: 'vless-tcp', old: 'vless', proto: 'VLESS', profile: '', label: 'xray_tcp', mark: '🟢' },
  hysteria2: { word: 'hysteria2', old: 'hysteria2', proto: 'HY2', profile: '', label: 'hy2', mark: '🟢' },
  xray_http_base: { word: 'vless-xhttp-base', old: 'xhttp-base', proto: 'XHTTP', profile: 'base', label: 'xray_http_base', mark: '🟡' },
  xray_http_multi: { word: 'vless-xhttp-multi', old: 'xhttp-multi', proto: 'XHTTP', profile: 'multi', label: 'xray_http_multi', mark: '🟠' },
  xray_http_antisib: { word: 'vless-xhttp-antisib', old: 'xhttp-antisib', proto: 'XHTTP', profile: 'antisib', label: 'xray_http_antisib', mark: '🔴' },
};
const OWN = 'own:';
// A route of several relays → the place it takes them from (null: any).
export const GROUPS = { relays: null, 'relays:internal': 'internal', 'relays:external': 'external' };
// Main and every relay; the servers named one by one, `servers:direct,relay:ru1`.
export const ALL = 'all';
const NAMED = 'servers:';
export const ORDERS = ['server', 'protocol'];
export const BUILTIN = ['flag', 'rand', 'proto', 'profile', 'route', 'relay', 'mark', 'n', 'label'];
const TYPE = 'type'; // protocol 3: the name of the key's own type
export const ACCESS = { approved: 'everybody', admins: 'admins' };

export const characters = (text) => [...text].length;
export const byteLength = (text) => new TextEncoder().encode(text).length;

// ── the address ─────────────────────────────────────────────────────────────

/** What the bot said in the page's address, `#t=<base64url of raw DEFLATE of JSON>`. Telegram puts its own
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
  if (!said || !PROTOCOLS.includes(said.p)) throw new Error('protocol');
  return said;
}

/** The part of the address every form has: who reads the page and what a name is filled in with. */
export const surroundings = (said) => ({
  protocol: said.p,
  language: said.l === 'en' ? 'en' : 'ru',
  relays: said.r.map(([name, marker, place, served]) => ({ name, marker, place, served: Boolean(served) })),
  flag: said.f,
  placeholders: said.h.map(([name, value, servers]) => ({ name, value, servers: servers || {} })),
});

/** The compact form of a template → the state its form works with. */
export function stateOf(said) {
  return {
    ...surroundings(said),
    id: said.i,
    version: said.v,
    name: said.n,
    kind: said.k,
    order: said.o === 'protocol' ? 'protocol' : 'server',
    access: said.a,
    description: said.d,
    descriptionEn: said.e,
    members: said.m.map(([member, route, name]) => ({ member, route, name: name || '' })),
    types: (said.t || []).map(([code, name, base, text]) => ({ code, name, base, text })),
    needsMembers: Boolean(said.u),
  };
}

// ── the key types ───────────────────────────────────────────────────────────

/** The admin's own type behind `own:<code>`; undefined: a factory one, or a type that is gone. */
export const ownType = (state, member) => state.types.find((type) => OWN + type.code === member);

/** Every key type there is to choose from: the factory ones, then the admin's own. */
export const membersOf = (state) => [...Object.keys(MEMBERS), ...state.types.map((type) => OWN + type.code)];

/** The factory type a key is: itself, or the base of an own one. */
const baseOf = (state, member) => {
  const own = ownType(state, member);
  return own ? own.base : member;
};

const exists = (state, member) => Object.hasOwn(MEMBERS, member) || Boolean(ownType(state, member));

function memberWord(state, member) {
  if (!Object.hasOwn(MEMBERS, member)) return member;
  return MEMBERS[member][state.protocol >= 2 ? 'word' : 'old'];
}

/** What a name may be made of, besides the admin's placeholders — of which one may be called «type» too.
 * `single`: a name of single keys as well, which have no number in a list. */
export function builtinOf(state) {
  const known = state.single ? BUILTIN.filter((name) => name !== 'n') : BUILTIN;
  return state.protocol >= 3 && !state.placeholders.some((ph) => ph.name === TYPE) ? [...known, TYPE] : known;
}

// ── the servers of a key ────────────────────────────────────────────────────

/** The servers a route names one by one (null: main); null for a group of them. */
export function namedServers(route) {
  if (route === ALL || route in GROUPS) return null;
  const parts = route.startsWith(NAMED) ? route.slice(NAMED.length).split(',') : [route];
  return parts.map((part) => (part === 'direct' ? null : part.slice('relay:'.length)));
}

/** The one way a choice of servers is written (services/key_templates.servers_route). */
export function routeOf(servers) {
  const chosen = new Set(servers);
  const written = chosen.has(null) ? ['direct'] : [];
  written.push(...[...chosen].filter((relay) => relay !== null).sort().map((relay) => `relay:${relay}`));
  return written.length === 1 ? written[0] : NAMED + written.join(',');
}

/** The servers a key on this route is on now: main (null) first, then the relays in their order. */
export function serversOf(state, route) {
  const served = state.relays.filter((relay) => relay.served);
  if (route === ALL) return [null, ...served.map((relay) => relay.name)];
  if (route in GROUPS) return served.filter((relay) => GROUPS[route] === null || relay.place === GROUPS[route]).map((relay) => relay.name);
  const named = namedServers(route);
  return [...(named.includes(null) ? [null] : []), ...served.filter((relay) => named.includes(relay.name)).map((relay) => relay.name)];
}

/** How the document writes it. The groups are read as they are stored. */
function routeWord(route) {
  if (route === ALL) return 'all servers';
  return route.startsWith(NAMED) ? route.slice(NAMED.length).split(',').join('+') : route;
}

const several = (route) => route === ALL || route in GROUPS || route.startsWith(NAMED);

/** Whether the order changes anything: some key is on several servers. */
export const orderMatters = (state) => state.members.some((m) => several(m.route));

// ── the text back ───────────────────────────────────────────────────────────

/** A name as the bot keeps it: one space between the words. */
export const oneLine = (text) => text.split(/\s+/).filter(Boolean).join(' ');

function described(head, text) {
  const [first, ...rest] = text.replace(/\r\n?/g, '\n').trim().split('\n');
  return [`${head}: ${first}`.trimEnd(), ...rest.map((line) => (line.trim() ? `  ${line}` : ''))];
}

/** The document. The comment of the first line names the template: the bot needs it when it was
 * restarted meanwhile and does not remember which one was open. */
export function documentOf(state) {
  return [
    `# id: ${state.id}`,
    `name: ${oneLine(state.name)}`,
    ...(state.version ? [`version: ${state.version}`] : []),
    `style: ${state.kind}`,
    ...(state.protocol >= 2 ? [`order: by ${state.order}`] : []),
    `access: ${ACCESS[state.access]}`,
    ...described('description ru', state.description),
    ...described('description en', state.descriptionEn),
    '',
    ...state.members.map((m) => [memberWord(state, m.member), routeWord(m.route), ...(m.name.trim() ? [m.name.trim()] : [])].join('|')),
  ].join('\n');
}

// ── names in the client ─────────────────────────────────────────────────────

/** The keys the template asks for, in the order of the subscription (services/key_templates.expand). */
export function slotsOf(state) {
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
    // By server: the keys of one route stand together, a group per server, where the first of them is.
    const together = state.order === 'server' && several(m.route);
    if (together && placed.has(m.route)) return;
    placed.add(m.route);
    for (const relay of serversOf(state, m.route)) {
      if (!together) add(m, relay, from);
      else state.members.forEach((same, i) => {
        if (same.route === m.route) add(same, relay, i);
      });
    }
  });
  return out;
}

const markerOf = (state, relay) => {
  const found = state.relays.find((one) => one.name === relay);
  return found ? found.marker : relay || '';
};

/** The name of the style (services/key_naming.style_display_name). */
function styleName(state, key, relay) {
  const member = baseOf(state, key);
  const label = `${MEMBERS[member].label}_${RAND.slice(0, 5)}`;
  let tail = state.kind === 'extended' ? MEMBERS[member].mark : state.flag;
  if (state.kind === 'basic' && member === 'hysteria2') tail += '(alt.)';
  if (relay) return `${label}_${markerOf(state, relay)}${tail}`;
  return tail ? `${label}_${tail}` : label;
}

/** A name template with its placeholders filled in (services/key_templates.render_name). */
export function render(state, text, member, relay, n) {
  const one = MEMBERS[baseOf(state, member)];
  const type = ownType(state, member);
  const known = {
    rand: RAND.slice(0, RAND_DEFAULT), proto: one.proto, profile: one.profile, route: relay || 'main',
    relay: relay ? markerOf(state, relay) : '', flag: state.flag, mark: one.mark, n: String(n),
    label: `${one.label}_${RAND.slice(0, 5)}`,
  };
  if (builtinOf(state).includes(TYPE)) known[TYPE] = type ? type.name : '';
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
  return slotsOf(state).filter((one) => exists(state, one.member)).map((one, i) => {
    // The name of its line, else the one its own type has, else the style's.
    const text = one.name.trim() || ownType(state, one.member)?.text;
    return {
      slot: one.slot,
      from: one.from,
      name: text ? render(state, text, one.member, one.relay, i + 1) : styleName(state, one.member, one.relay),
    };
  });
}

// ── checks ──────────────────────────────────────────────────────────────────

function percentEncoded(text) {
  let size = 0;
  for (const byte of new TextEncoder().encode(text)) size += /[A-Za-z0-9_.~/-]/.test(String.fromCharCode(byte)) ? 1 : 3;
  return size;
}

/** What is wrong with the name of the key `m` on its servers: [code, params], or null. */
export function nameProblem(state, m) {
  const text = m.name.trim();
  if (!text) return null;
  if (characters(text) > NAME_TEMPLATE_MAX) return ['name_long', { max: NAME_TEMPLATE_MAX }];
  const left = text.replace(/\{[^{}]*\}/g, '');
  if (/[{}]/.test(left)) return ['braces', {}];
  for (const [, word] of text.matchAll(/\{([^{}]*)\}/g)) {
    const rand = /^rand:(\d{1,2})$/.exec(word);
    if (rand) {
      if (Number(rand[1]) < 1 || Number(rand[1]) > RAND.length) return ['rand', { max: RAND.length }];
    } else if (!builtinOf(state).includes(word) && !state.placeholders.some((ph) => ph.name === word)) {
      return ['unknown', { name: word }];
    }
  }
  const relays = state.relays.map((relay) => relay.name);
  let servers = namedServers(m.route);
  if (m.route === ALL) servers = [null, ...relays];
  else if (!servers) servers = relays.length ? relays : [null]; // whatever their places now: one may move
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
  const name = oneLine(state.name);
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
    if (!exists(state, m.member)) {
      wrong(i, 'type', { type: m.member.slice(OWN.length) });
      return;
    }
    const gone = (namedServers(m.route) || []).find((name) => name !== null && !state.relays.some((relay) => relay.name === name));
    if (gone !== undefined) {
      wrong(i, 'route', { route: gone });
      return;
    }
    const problem = nameProblem(state, m);
    if (problem) wrong(i, ...problem);
  });
  return out;
}

/** The first key and servers that are not in the list yet, for «add»: on all the servers while it can be. */
export function nextMember(state) {
  const first = state.protocol >= 2 ? [ALL, 'direct'] : ['direct'];
  const routes = [...first, ...state.relays.map((relay) => `relay:${relay.name}`), ...Object.keys(GROUPS)];
  for (const route of routes) {
    for (const member of membersOf(state)) {
      if (!state.members.some((m) => m.member === member && m.route === route)) return { member, route, name: '' };
    }
  }
  return { member: 'xray_tcp', route: first[0], name: '' };
}
