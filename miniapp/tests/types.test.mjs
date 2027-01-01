// node --test miniapp/tests/types.test.mjs — the form of a key type against what the bot expects (samples.json).

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { deflateRawSync } from 'node:zlib';

import { MEMBERS, builtinOf, readAddress } from '../core.js';
import {
  CONCURRENCY, CONNECTIONS, SETTINGS, activeOf, boundsOf, canonical, leftOut, limitsConnections, lockedOf, readImport, setBase, settingsOf,
  takeImport, typeDocumentOf, typePreviewOf, typeProblemsOf, typeStateOf,
} from '../keytype.js';
import { STRINGS } from '../strings.js';

const samples = JSON.parse(readFileSync(new URL('./samples.json', import.meta.url), 'utf8'));
const RESERVED = Object.values(STRINGS).flatMap((words) => Object.keys(MEMBERS).map((member) => words[member]));
const limitsOf = ([modes, post, low, high]) => ({ modes, post, padding: [low, high] });
const opened = (title) => typeStateOf(samples.forms.find((one) => one.title === title).state);
const lineOf = (state, name) => typeDocumentOf(state).split('\n').find((line) => line.startsWith(`${name}:`));

test('the text and the names are the ones the bot expects', () => {
  for (const one of samples.forms) {
    const packed = deflateRawSync(JSON.stringify(one.state)).toString('base64url');
    const state = typeStateOf(readAddress(`#t=${packed}&tgWebAppVersion=9.1`));
    assert.equal(typeDocumentOf(state), one.text, one.title);
    assert.deepEqual(typePreviewOf(state), one.names, one.title);
    assert.deepEqual(typeProblemsOf(state, RESERVED), [], one.title);
  }
});

test('the form finds what the bot refuses, and has the words for it', () => {
  for (const one of samples.form_problems) {
    const found = typeProblemsOf(typeStateOf(one.state), RESERVED);
    assert.deepEqual(found.map(({ where, code }) => [where, code]).sort(), [...one.problems].sort(), one.title);
    for (const { code, params } of found) {
      for (const words of Object.values(STRINGS)) {
        const holes = [...words[`problem_${code}`].matchAll(/\{(\w+)\}/g)].map(([, name]) => name);
        assert.ok(holes.every((name) => name in params || code === 'rand' || code === 'unknown'), code);
      }
    }
  }
});

test('a link or a JSON says the same here and in the bot', () => {
  for (const one of samples.imports) {
    let found;
    try {
      const { refused, ...said } = readImport(one.text, limitsOf(one.limits));
      found = { ...said, refused: refused.map(([name, code]) => [name, code]) };
      for (const [, code] of refused) assert.ok(STRINGS.ru[`problem_${code}`], code);
    } catch (error) {
      found = { error: error.message };
      assert.ok(STRINGS.ru[`import_${error.message}`], error.message);
      assert.ok(!error.cause);
    }
    assert.deepEqual(found, one.found, one.title);
  }
  assert.throws(() => readImport(`{"extra": "${'я'.repeat(8 * 1024)}"}`, limitsOf(samples.imports[0].limits)), { message: 'size' });
});

test('a link goes over the settings it has a say about', () => {
  const { limits } = opened('every setting');
  const state = opened('every setting');
  takeImport(state, readImport('{"extra": {"xmux": {"maxConnections": 4}}}', limits));
  // `extra` alone says nothing of the fingerprint, the path and the mode.
  assert.equal(lineOf(state, 'fingerprint'), 'fingerprint: chrome');
  assert.equal(lineOf(state, 'mode'), 'mode: packet-up');
  assert.equal(lineOf(state, 'noGRPCHeader'), 'noGRPCHeader:');
  assert.equal(lineOf(state, CONNECTIONS), `${CONNECTIONS}: 4`);
  assert.equal(lineOf(state, CONCURRENCY), `${CONCURRENCY}:`);
  assert.equal(state.shared, CONNECTIONS);
  takeImport(state, readImport('{"extra": {"xmux": {"maxConcurrency": 8}}}', limits));
  assert.equal(lineOf(state, CONCURRENCY), `${CONCURRENCY}: 8`);

  // A type that exists keeps its base; a new one takes the base of the link.
  const tcp = readImport('vless://a@b:443?type=tcp&fp=firefox', limits);
  const before = typeDocumentOf(state);
  assert.throws(() => takeImport(state, tcp), { message: 'base' });
  assert.equal(typeDocumentOf(state), before);
  const fresh = opened('a new one on a profile');
  takeImport(fresh, tcp);
  assert.equal(fresh.base, 'xray_tcp');
  assert.ok(typeDocumentOf(fresh).endsWith('\nfingerprint: firefox\nspiderX:'));
  const profile = opened('a new one on a profile');
  takeImport(profile, readImport('{"extra": {}}', limits));
  assert.equal(profile.base, 'xray_http_multi', 'the profile is not in a link');
});

test('a field that does nothing now is hidden and comes back', () => {
  const state = opened('a POST outside packet-up');
  assert.deepEqual(leftOut(state), ['scMaxEachPostBytes', 'scMinPostsIntervalMs']);
  assert.ok(!activeOf(state).includes('scMaxEachPostBytes'));
  state.values.scMaxEachPostBytes = 'что угодно';
  assert.deepEqual(typeProblemsOf(state), [], 'what is not sent is not wrong');
  assert.equal(lineOf(state, 'scMaxEachPostBytes'), 'scMaxEachPostBytes:');
  state.values.mode = 'packet-up';
  assert.deepEqual(leftOut(state), []);
  assert.deepEqual(typeProblemsOf(state).map(({ where }) => where), ['scMaxEachPostBytes']);
  assert.equal(lineOf(state, 'scMaxEachPostBytes'), 'scMaxEachPostBytes: что угодно', 'as it was typed');
  // The mode of the server's keys counts while the type names none.
  state.values.mode = '';
  state.usualMode = 'packet-up';
  assert.ok(activeOf(state).includes('scMaxEachPostBytes'));

  state.values[CONCURRENCY] = '8';
  assert.equal(state.shared, CONNECTIONS);
  assert.deepEqual(leftOut(state), [CONCURRENCY]);
  assert.ok(limitsConnections(state));
  state.shared = CONCURRENCY;
  assert.deepEqual([lineOf(state, CONNECTIONS), lineOf(state, CONCURRENCY)], [`${CONNECTIONS}:`, `${CONCURRENCY}: 8`]);
  state.shared = CONNECTIONS;
  assert.equal(lineOf(state, CONNECTIONS), `${CONNECTIONS}: 2`);
});

test('another base brings its own settings and keeps what was typed', () => {
  const state = opened('a new one');
  state.values.fingerprint = 'safari';
  setBase(state, 'xray_http_multi');
  const brought = samples.forms.find(({ title }) => title === 'a new one').state.g.xray_http_multi;
  for (const [name, value] of Object.entries(brought)) assert.equal(state.values[name], String(value), name);
  state.values[CONNECTIONS] = '7';
  setBase(state, 'xray_http_base');
  assert.equal(state.values[CONNECTIONS], '7');
  assert.equal(state.values['xmux.cMaxReuseTimes'], '');
  assert.equal(state.values.fingerprint, 'safari');
  setBase(state, 'hysteria2');
  assert.ok(typeDocumentOf(state).endsWith('\nbase: hysteria2\naccess: admins\nname in the client:'));
  assert.deepEqual([settingsOf('hysteria2'), activeOf(state), leftOut(state)], [[], [], []]);
  setBase(state, 'xray_tcp');
  assert.equal(lineOf(state, 'fingerprint'), 'fingerprint: safari');
});

test('a value has one form', () => {
  for (const [name, value, stored] of [
    ['fingerprint', 'Safari', 'safari'], ['spiderX', ' /a b ', '/a b'], ['noGRPCHeader', false, null], ['xPaddingBytes', '100 – 1000', '100-1000'],
    ['scMaxEachPostBytes', '500000', 500000], [CONNECTIONS, '4-4', 4], ['xmux.hKeepAlivePeriod', 0, 0], ['mode', '', null], ['mode', null, null],
  ]) assert.equal(canonical(name, value), stored, name);
  for (const [name, value] of [['fingerprint', 'sa fari'], ['noGRPCHeader', 'yes'], ['xPaddingBytes', true], [CONNECTIONS, 1.5], ['spiderX', '/a\u0007'], ['mode', ['auto']]]) {
    assert.throws(() => canonical(name, value), { message: SETTINGS[name].kind }, name);
  }
  assert.deepEqual(boundsOf('scMaxEachPostBytes', limitsOf([[], 5, 1, 2])), [10000, 5]);
  assert.deepEqual(boundsOf('xPaddingBytes', limitsOf([[], 5, 1, 2])), [1, 2]);
});

test('a fingerprint that is gone, from a bot of before: the form opens and says what there is instead', () => {
  const state = opened('on VLESS TCP');
  state.values.fingerprint = 'edge';
  assert.deepEqual(typeProblemsOf(state, RESERVED), [{ where: 'fingerprint', code: 'word', params: { known: 'firefox, chrome, safari' } }]);
  assert.equal(lineOf(state, 'fingerprint'), 'fingerprint: edge');
});

test('the server decides the rest: its fields are named, a number is not offered', () => {
  for (const [member, last] of [['xray_tcp', 'flow'], ['xray_http_base', 'path'], ['hysteria2', 'sni']]) {
    assert.equal(lockedOf(member).at(-1), last);
    for (const name of lockedOf(member)) for (const words of Object.values(STRINGS)) assert.ok(words[`locked_${name}`], name);
  }
  assert.ok(!builtinOf({ ...opened('on VLESS TCP') }).includes('n') && builtinOf(opened('on VLESS TCP')).includes('type'));
});
