import { test } from 'node:test';
import assert from 'node:assert/strict';
import { STRINGS, t } from '../js/i18n.js';

test('English and Danish have the same keys and placeholders', () => {
  assert.deepEqual(Object.keys(STRINGS.da).sort(), Object.keys(STRINGS.en).sort());
  const placeholders = text => (text.match(/\{\w+\}/g) ?? []).sort();
  for (const key of Object.keys(STRINGS.en)) {
    assert.deepEqual(placeholders(STRINGS.da[key]), placeholders(STRINGS.en[key]), key);
  }
});

test('t() fills placeholders and falls back to the key', () => {
  assert.equal(t('countMany', { n: 12 }), '12 courses');
  assert.equal(t('no.such.key'), 'no.such.key');
});
