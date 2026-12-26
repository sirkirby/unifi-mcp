import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';
import { setImmediate } from 'node:timers/promises';

const read = path => readFileSync(new URL('../../docs/' + path, import.meta.url), 'utf8');
const snapshot = JSON.parse(read('data/project-stats.json'));
const label = count => '★ ' + count.toLocaleString();
const live = snapshot.github.stars + 100;

function storage() {
  const values = new Map();
  return {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, String(value))
  };
}

// Run the real header before deferred scripts, then record every visible change.
async function visit(page, localStorage, github) {
  const header = read(page).match(/<header\b[^>]*>([\s\S]*?)<\/header\s*>/i)[1];
  const changes = [];
  const stars = {
    value: header.match(/<span data-stars>([^<]*)<\/span>/)[1],
    get textContent() { return this.value; },
    set textContent(text) { this.value = text; changes.push(text); }
  };
  const context = vm.createContext({
    localStorage,
    location: { hash: '' },
    window: { addEventListener() {} },
    document: {
      querySelector(selector) {
        if (selector === '[data-stars]') return stars;
        if (selector === '[data-project-stats]' && page === 'index.html') return {};
        return null;
      },
      querySelectorAll: selector => selector === '[data-stars]' ? [stars] : [],
      getElementById: () => null
    },
    async fetch(url) {
      if (url === '/data/project-stats.json') return { ok: true, json: async () => snapshot };
      if (github === undefined) throw new Error('offline');
      const data = { stargazers_count: github };
      return { ok: true, json: async () => data };
    }
  });
  for (const [, script] of header.matchAll(/<script\s*>([\s\S]*?)<\/script\s*>/gi)) {
    vm.runInContext(script, context);
  }
  const initial = stars.textContent;
  changes.length = 0;
  vm.runInContext(read('app.js'), context);
  await setImmediate();
  return { initial, changes };
}

test('navigation paints the saved count immediately and never replays the snapshot', async () => {
  const cache = storage();
  assert.deepEqual(await visit('index.html', cache, live), {
    initial: label(snapshot.github.stars), changes: [label(live)]
  });
  assert.deepEqual(await visit('sponsor/index.html', cache, live), { initial: label(live), changes: [] });
  assert.deepEqual(await visit('index.html', cache, live - 1), {
    initial: label(live), changes: [label(live - 1)]
  });
  assert.deepEqual(await visit('sponsor/index.html', cache), {
    initial: label(live - 1), changes: []
  });
  assert.deepEqual(await visit('index.html', cache, null), {
    initial: label(live - 1), changes: []
  });
});

test('invalid or blocked storage leaves the fallback and live refresh working', async () => {
  const blocked = () => { throw new Error('blocked'); };
  for (const getItem of [blocked, () => 'broken', () => '-1', () => '1.5']) {
    assert.deepEqual(await visit('index.html', { getItem, setItem: blocked }, live), {
      initial: label(snapshot.github.stars), changes: [label(live)]
    });
  }
});
