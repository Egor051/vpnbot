// node --test miniapp/tests/core.test.mjs — the page's logic against what the bot expects (samples.json).

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { deflateRawSync } from 'node:zlib';

import { byteLength, documentOf, nextMember, previewOf, problemsOf, readAddress, stateOf } from '../core.js';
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
    assert.deepEqual(readAddress(hash + tail), stateOf(samples.cases[0].state));
  }
  for (const [bad, code] of [['', 'empty'], ['#tgWebAppData=x', 'empty'], ['#t=', 'empty'], ['#t=AAAA', 'damaged'], [hash.slice(0, -9), 'damaged']]) {
    assert.throws(() => readAddress(bad), { message: code }, bad.slice(0, 20));
  }
  const other = deflateRawSync(JSON.stringify({ ...samples.cases[0].state, p: 99 })).toString('base64url');
  assert.throws(() => readAddress(`#t=${other}`), { message: 'protocol' });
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
  assert.ok(documentOf(state).includes('\nvless|direct|a|b|\n'));
  assert.equal(byteLength('я🟢'), 6);
});

test('a new key is one that is not there yet', () => {
  const state = stateOf(samples.cases[2].state);
  for (let i = 0; i < 12; i += 1) state.members.push(nextMember(state));
  assert.deepEqual(problemsOf(state), []);
});

test('both languages have the same words', () => {
  assert.deepEqual(Object.keys(STRINGS.ru), Object.keys(STRINGS.en));
  const holes = (text) => [...text.matchAll(/\{(\w+)\}/g)].map(([, name]) => name).sort();
  for (const [key, text] of Object.entries(STRINGS.ru)) assert.deepEqual(holes(STRINGS.en[key]), holes(text), key);
});
