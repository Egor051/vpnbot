// node --test miniapp/tests/core.test.mjs — the page's logic against what the bot expects (samples.json).

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { deflateRawSync } from 'node:zlib';

import {
  MEMBERS, builtinOf, byteLength, documentOf, membersOf, namedServers, nextMember, orderMatters, previewOf, problemsOf, readAddress, routeOf, serversOf, stateOf,
} from '../core.js';
import { inflateRaw } from '../inflate.js';
import { STRINGS } from '../strings.js';

const samples = JSON.parse(readFileSync(new URL('./samples.json', import.meta.url), 'utf8'));

test('the names are the ones the bot gives', () => {
  for (const one of samples.cases) {
    assert.deepEqual(previewOf(stateOf(one.state)).map(({ name }) => name), one.names, one.title);
    assert.deepEqual(problemsOf(stateOf(one.state)), [], one.title);
  }
});

test('the page finds what the bot refuses', () => {
  for (const one of samples.wrong) {
    const found = problemsOf(stateOf(one.state));
    assert.deepEqual(found.map(({ where, code }) => [where, code]), one.problems, one.title);
    for (const { code } of found) for (const words of Object.values(STRINGS)) assert.ok(words[`problem_${code}`], code);
  }
});

test('the address is read, whatever Telegram adds behind it', () => {
  const hash = samples.address.slice(samples.address.indexOf('#'));
  for (const tail of ['', '&tgWebAppVersion=9.1&tgWebAppPlatform=ios', '?tgWebAppData=&tgWebAppVersion=9.1', '#tgWebAppData=x']) {
    assert.deepEqual(readAddress(hash + tail), samples.cases[0].state);
  }
  for (const [bad, code] of [['', 'empty'], ['#tgWebAppData=x', 'empty'], ['#t=', 'empty'], ['#t=AAAA', 'damaged'], [hash.slice(0, -9), 'damaged']]) {
    assert.throws(() => readAddress(bad), { message: code }, bad.slice(0, 20));
  }
  const other = deflateRawSync(JSON.stringify({ ...samples.cases[0].state, p: 99 })).toString('base64url');
  assert.throws(() => readAddress(`#t=${other}`), { message: 'protocol' });
});

test('a bot that was not updated gets the text it can read', () => {
  assert.deepEqual(samples.old.map(({ state }) => state.p), [1, 1, 1, 2, 2, 2, 3, 3, 3]);
  for (const one of samples.old) {
    const packed = deflateRawSync(JSON.stringify(one.state)).toString('base64url');
    const state = stateOf(readAddress(`#t=${packed}`));
    assert.equal(state.protocol, one.state.p);
    assert.equal(documentOf(state), one.text, one.title);
    assert.deepEqual(previewOf(state).map(({ name }) => name), one.names, one.title);
    for (let i = 0; i < 12; i += 1) state.members.push(nextMember(state));
    assert.deepEqual(problemsOf(state), []);
    const text = documentOf(state);
    if (state.protocol < 3) assert.ok(!text.includes('own:') && !builtinOf(state).includes('type'), text);
    if (state.protocol === 1) assert.ok(!text.includes('all servers') && !text.includes('order:') && !text.includes('vless-xhttp') && !text.includes('+'), text);
  }
});

test('the key types of the admin stand behind the factory ones', () => {
  const state = stateOf(samples.cases.find(({ title }) => title === 'own key types').state);
  assert.deepEqual(membersOf(state), [...Object.keys(MEMBERS), 'own:vless-edge', 'own:tihiy', 'own:hy']);
  assert.ok(documentOf(state).includes('\nown:vless-edge|all servers\n') && documentOf(state).includes('\nown:tihiy|relay:ru1|{type}: '));
  assert.ok(builtinOf(state).includes('type'));
  // One type on its base's servers is another key; an own placeholder called «type» is the one that counts.
  const shown = () => previewOf(state).find(({ slot }) => slot === 'own:vless-edge@main').name;
  assert.equal(shown(), '🇳🇱 VLESS Edge k3x');
  state.placeholders.push({ name: 'type', value: 'мой', servers: {} });
  assert.equal(shown(), '🇳🇱 мой k3x');
  assert.ok(!builtinOf(state).includes('type'));
  state.members = Object.keys(MEMBERS).map((member) => ({ member, route: 'all', name: '' }));
  assert.deepEqual(nextMember(state), { member: 'own:vless-edge', route: 'all', name: '' });
});

test('servers chosen one by one have one form', () => {
  for (const [servers, route] of [
    [['ru1', null, 'ru1'], 'servers:direct,relay:ru1'], [[null], 'direct'], [['ru1'], 'relay:ru1'],
    [['ru1', 'de'], 'servers:relay:de,relay:ru1'], [['main', null], 'servers:direct,relay:main'],
  ]) {
    assert.equal(routeOf(servers), route);
    assert.equal(routeOf(namedServers(route)), route);
  }
  const state = stateOf(samples.cases[0].state);
  assert.equal(namedServers('all'), null);
  assert.deepEqual(serversOf(state, 'all'), [null, 'ru1', 'de'], 'a relay out of subscriptions gives no key');
  assert.deepEqual(serversOf(state, 'servers:direct,relay:de,relay:off'), [null, 'de']);
});

test('the order moves the keys and never changes which they are', () => {
  const state = stateOf(samples.cases[0].state);
  state.members = [{ member: 'xray_tcp', route: 'all', name: '' }, { member: 'hysteria2', route: 'all', name: '' }];
  const slots = () => previewOf(state).map(({ slot }) => slot);
  assert.deepEqual(slots(), ['xray_tcp@main', 'hysteria2@main', 'xray_tcp@ru1', 'hysteria2@ru1', 'xray_tcp@de', 'hysteria2@de']);
  state.order = 'protocol';
  assert.deepEqual(slots(), ['xray_tcp@main', 'xray_tcp@ru1', 'xray_tcp@de', 'hysteria2@main', 'hysteria2@ru1', 'hysteria2@de']);
  assert.ok(documentOf(state).includes('\norder: by protocol\n') && documentOf(state).includes('\nvless-tcp|all servers\n'));
  assert.ok(orderMatters(state));
  state.members = [{ member: 'xray_tcp', route: 'relay:ru1', name: '' }, { member: 'xray_tcp', route: 'direct', name: '' }];
  assert.ok(!orderMatters(state));
  assert.deepEqual(slots(), ['xray_tcp@ru1', 'xray_tcp@main']);
});

test('every kind of DEFLATE block is unpacked, and a damaged one never loops', () => {
  const text = Buffer.from('{flag} Основной {rand} '.repeat(200) + Array.from({ length: 900 }, (_, i) => i * 7919 % 977).join());
  for (const level of [0, 1, 6, 9]) for (const strategy of [0, 1, 2, 3, 4]) {
    assert.deepEqual(Buffer.from(inflateRaw(deflateRawSync(text, { level, strategy }))), text);
  }
  assert.equal(inflateRaw(deflateRawSync(Buffer.alloc(0))).length, 0);
  assert.throws(() => inflateRaw(deflateRawSync(Buffer.alloc(70000))), /damaged/, 'more than there can be');
  const packed = deflateRawSync(text);
  for (let i = 0; i < packed.length; i += 37) {
    const broken = Uint8Array.from(packed);
    broken[i] ^= 0x5a;
    try {
      inflateRaw(broken);
    } catch (error) {
      assert.equal(error.message, 'damaged');
    }
  }
});

test('the text keeps every line of a description and a name with a bar', () => {
  const state = stateOf(samples.cases[0].state);
  const text = documentOf(state).split('\n');
  assert.equal(text[0], '# id: 7');
  assert.ok(text.includes('name: Семья | дом') && text.includes('  # не примечание') && text.includes('  стиль: тоже нет | да'));
  assert.ok(text.includes('hysteria2|direct'), 'no name: no third column');
  state.members[0].name = ' a|b| ';
  assert.ok(documentOf(state).includes('\nvless-tcp|direct|a|b|\n'));
  assert.equal(byteLength('я🟢'), 6);
});

test('a new key is one that is not there yet', () => {
  const state = stateOf(samples.cases.find(({ title }) => title === 'a new one').state);
  assert.deepEqual(nextMember(state), { member: 'xray_tcp', route: 'all', name: '' });
  for (let i = 0; i < 12; i += 1) state.members.push(nextMember(state));
  assert.deepEqual(problemsOf(state), []);
});

test('both languages have the same words', () => {
  assert.deepEqual(Object.keys(STRINGS.ru), Object.keys(STRINGS.en));
  for (const member of Object.keys(MEMBERS)) assert.ok(STRINGS.ru[member] && STRINGS.en[member], member);
  const holes = (text) => [...text.matchAll(/\{(\w+)\}/g)].map(([, name]) => name).sort();
  for (const [key, text] of Object.entries(STRINGS.ru)) assert.deepEqual(holes(STRINGS.en[key]), holes(text), key);
});
