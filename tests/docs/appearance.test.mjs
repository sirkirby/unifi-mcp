import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

const script = readFileSync(new URL('../../docs/appearance.js', import.meta.url), 'utf8');

function visit(localStorage) {
  const root = { dataset: {} };
  const select = {};
  const system = { matches: false, addEventListener(_, handler) { this.change = handler; } };
  let ready;
  vm.runInNewContext(script, {
    localStorage,
    matchMedia: () => system,
    document: {
      documentElement: root,
      querySelector: selector => selector === '.appearance select' ? select : {},
      addEventListener(event, handler) {
        if (event === 'DOMContentLoaded') ready = handler;
      },
    },
  });
  const firstPaint = root.dataset.theme;
  ready();
  return {
    firstPaint, select,
    theme: () => root.dataset.theme,
    choose(value) { select.value = value; select.onchange(); },
    systemDark(matches) { system.matches = matches; system.change(); },
  };
}

test('manual theme survives navigation and System resumes following the device', () => {
  const store = new Map();
  const storage = {
    getItem: key => store.get(key),
    setItem: (key, value) => store.set(key, value),
    removeItem: key => store.delete(key),
  };
  const page = visit(storage);
  assert.equal(page.select.value, 'system');
  page.systemDark(true);
  assert.equal(page.theme(), 'dark');
  page.choose('light');
  assert.equal(page.theme(), 'light');
  page.choose('dark');
  page.systemDark(false);
  assert.equal(page.theme(), 'dark');

  const next = visit(storage);
  assert.equal(next.firstPaint, 'dark');
  assert.equal(next.select.value, 'dark');
  next.choose('system');
  assert.equal(next.theme(), 'light');
  next.systemDark(true);
  assert.equal(next.theme(), 'dark');
  assert.equal(visit(storage).select.value, 'system');
});

test('blocked storage still allows theme selection for this page', () => {
  const blocked = () => { throw new Error('blocked'); };
  const page = visit({ getItem: blocked, setItem: blocked, removeItem: blocked });
  assert.equal(page.firstPaint, 'light');
  page.choose('dark');
  assert.equal(page.theme(), 'dark');
  page.choose('system');
  assert.equal(page.theme(), 'light');
});
