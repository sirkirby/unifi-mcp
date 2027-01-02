import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { setImmediate } from 'node:timers/promises';
import vm from 'node:vm';

const read = name => readFileSync(new URL('../../docs/' + name, import.meta.url), 'utf8');
const snapshot = JSON.parse(read('data/project-stats.json'));
const updated = new Date(Date.parse(snapshot.generated_at) + 86400000).toISOString();
const site = 'https://unifimcp.com';

function project() {
  function totals(source) {
    const packages = Object.fromEntries(Object.keys(source.packages).map(name => [name, 100]));
    return { packages, total: Object.keys(packages).length * 100, updated };
  }
  return {
    repo: 'sirkirby/unifi-mcp',
    contributors: 78, // all-time, including the owner
    community: { days: 90, merged: 30, people: 12, updated },
    downloads: {
      pypi: { days: 30, ...totals(snapshot.python) },
      containers: totals(snapshot.containers)
    }
  };
}

// Exercise the deferred script. Record only changes to the generated HTML.
async function visit(data, { status = 200, origin = site, homepage = true } = {}) {
  const writes = {};
  const requests = [];
  const times = {};
  const context = {
    location: { hash: '', origin },
    window: { addEventListener() {} },
    document: {
      querySelector(selector) {
        if (selector === '[data-project-stats]' && homepage) return {};
        const name = selector.match(/^\[data-updated="(\w+)"\]$/)?.[1];
        if (name) {
          times[name] = { dateTime: snapshot.generated_at };
          return times[name];
        }
        return null;
      },
      querySelectorAll(selector) {
        const name = selector.match(/^\[data-stat="(\w+)"\]$/)?.[1];
        return name ? [{ set textContent(text) { writes[name] = text; } }] : [];
      },
      getElementById: () => null
    },
    async fetch(url, options) {
      requests.push({ url, ...options });
      if (!data) throw new Error('blocked');
      return { ok: status === 200, json: async () => data };
    }
  };
  vm.runInNewContext(read('app.js'), context);
  await setImmediate();
  return { writes, requests, times };
}

test('one public project request refreshes complete totals and the rolling community pair', async () => {
  const { writes, requests, times } = await visit(project());
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, 'https://api.chriskirby.net/v1/projects/unifi-mcp');
  assert.equal(requests[0].credentials, 'omit');
  assert.equal(requests[0].referrerPolicy, 'no-referrer');
  assert.deepEqual(writes, {
    python: '800', python_packages: '8', containers: '900', containers_packages: '9',
    community: '30', contributors: '12'
  });
  for (const name of ['python', 'containers', 'community']) {
    assert.equal(times[name].dateTime, updated);
    assert.match(times[name].textContent, / UTC$/);
  }
  assert.deepEqual((await visit(project(), { homepage: false })).requests, []);
  assert.deepEqual((await visit(project(), { origin: 'http://localhost:8766' })).requests, []);
});

test('new packages increase both the count and total without replacing a required package', async () => {
  const data = project();
  data.community = null;
  data.downloads.containers = null;
  const pypi = data.downloads.pypi;
  pypi.packages = { 'new-distribution': 20, ...pypi.packages };
  pypi.total += 20;
  assert.deepEqual((await visit(data)).writes, { python: '820', python_packages: '9' });
  pypi.packages['new-distribution'] = null;
  pypi.total -= 20;
  assert.deepEqual((await visit(data)).writes, {});
  delete pypi.packages['new-distribution'];
  pypi.packages['unifi-mcp'] = 0;
  assert.deepEqual((await visit(data)).writes, {});
  delete pypi.packages['unifi-mcp'];
  delete pypi.packages['unifi-drive-mcp'];
  pypi.packages['replacement'] = 100;
  assert.deepEqual((await visit(data)).writes, {});
});

test('incomplete, stale or inconsistent readings do not block healthy sources', async () => {
  const data = project();
  data.downloads.pypi.total = null;
  data.downloads.containers.updated = '2020-01-01T00:00:00Z';
  assert.deepEqual((await visit(data)).writes, { community: '30', contributors: '12' });

  data.community = { days: 90, merged: 0, people: 0, updated };
  assert.deepEqual((await visit(data)).writes, { community: '0', contributors: '0' });

  const mixed = project();
  delete mixed.downloads.containers.packages['unifi-mcp'];
  mixed.downloads.containers.total -= 100;
  mixed.community.days = 30;
  assert.deepEqual((await visit(mixed)).writes, { python: '800', python_packages: '8' });

  const bad = project();
  bad.downloads.pypi.total++;
  bad.downloads.containers.updated = '2028-02-31T00:00:00Z';
  bad.community.people = bad.community.merged + 1;
  assert.deepEqual((await visit(bad)).writes, {});
});

test('missing API fields, invalid responses and outages preserve the dated HTML', async () => {
  for (const data of [undefined, { repo: 'sirkirby/unifi-mcp', contributors: 78 },
    { ...project(), repo: 'someone/else' }, { ...project(), community: null, downloads: null }]) {
    assert.deepEqual((await visit(data)).writes, {});
  }
  for (const status of [429, 503]) assert.deepEqual((await visit(project(), { status })).writes, {});
});
