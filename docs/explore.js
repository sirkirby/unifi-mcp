// Only the homepage loads this script. All examples run locally.
const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));

const labels = ['Look', 'Change', 'Disrupt'],
  levels = [0, 1];
const examples = ['List devices', 'Rename a device', 'Restart a device'];
function checkLimits() {
  $$('#limits button').forEach((b, i) =>
    b.setAttribute('aria-pressed', i % 3 === levels[Math.floor(i / 3)]),
  );
  $('#outcomes').innerHTML = examples
    .map(
      (action, i) =>
        '<div>' +
        action +
        (i <= Math.min(...levels) ? '<b>✓ Within limits</b>' : '<span>× Restricted</span>') +
        '</div>',
    )
    .join('');
}
for (const [i, name] of ['Bot access', 'Home limit for Network'].entries()) {
  const group = document.createElement('div');
  group.innerHTML =
    '<strong>' +
    name +
    '</strong><div class="seg" role="group" aria-label="' +
    name +
    '">' +
    labels.map((x) => '<button>' + x + '</button>').join('') +
    '</div>';
  group.querySelectorAll('button').forEach(
    (b, j) =>
      (b.onclick = () => {
        levels[i] = j;
        checkLimits();
      }),
  );
  $('#limits').append(group);
}
checkLimits();
const requests = [
  ['curl -s "$API_URL/v1/sites/default/clients?limit=10" \\', '  -H "Authorization: Bearer $API_KEY"'],
  [
    'query {',
    '  network {',
    '    clients(controller: "<id>") {',
    '      items { mac hostname }',
    '    }',
    '  }',
    '}',
  ],
  ['{', '  "tool": "unifi_list_clients",', '  "arguments": { "limit": 10 }', '}'],
];
const notes = [
  'GET · Set API_URL and a read-scoped API_KEY. This example uses one registered controller.',
  'POST /v1/graphql · Supply your controller ID and a read-scoped key.',
  'Network MCP · Pass these arguments to unifi_read on a single-console server.',
];
function code(i) {
  $$('#code-tabs button:not(.copy)').forEach((b, j) => b.setAttribute('aria-pressed', i === j));
  $('#snippet').textContent = requests[i].join('\n');
  $('#explain').textContent = notes[i];
}
$$('#code-tabs button:not(.copy)').forEach((b, i) => (b.onclick = () => code(i)));
code(0);
$$('.copy').forEach(
  (b) =>
    (b.onclick = async () => {
      const target = b.closest('.terminal') ? $('#snippet') : $('.cmd code');
      try {
        await navigator.clipboard.writeText(target.textContent);
        b.textContent = 'Copied';
      } catch {
        const r = document.createRange();
        r.selectNodeContents(target);
        window.getSelection().removeAllRanges();
        window.getSelection().addRange(r);
        b.textContent = 'Selected';
      }
      setTimeout(() => (b.textContent = 'Copy'), 1700);
    }),
);
const names = {
  network: 'Network',
  protect: 'Protect',
  access: 'Access',
  drive: 'Drive',
  innerspace: 'InnerSpace',
  sitemanager: 'Site Manager',
};

let filter = '',
  max = 5,
  tools = [];
function apply(product) {
  filter = product;
  max = 5;
  $('.search input').value = '';
  render();
}
function render() {
  const q = $('.search input').value.trim().toLowerCase();
  const matches = tools.filter((t) => (!filter || filter === t.product) && t.search.includes(q));
  if (q) matches.sort((a, b) => Number(b.name.includes(q)) - Number(a.name.includes(q)));
  $('#matches').textContent = matches.length + (matches.length === 1 ? ' tool' : ' tools');
  $$('.filters button').forEach((b) => b.setAttribute('aria-pressed', filter === b.dataset.name));
  const results = $('#results');
  results.replaceChildren();
  for (const { product, name, action, summary } of matches.slice(0, max)) {
    const d = document.createElement('details');
    d.innerHTML = '<summary><small></small><code></code><b></b></summary><p></p><a></a>';
    d.querySelector('small').textContent = names[product];
    d.querySelector('code').textContent = name;
    d.querySelector('b').textContent = action;
    d.querySelector('p').textContent = summary;
    const guide = d.querySelector('a');
    guide.href = 'https://github.com/sirkirby/unifi-mcp/blob/main/apps/' + product + '/docs/tools.md';
    guide.textContent = 'Open ' + names[product] + ' catalog ↗';
    results.append(d);
  }
  if (!matches.length) results.textContent = 'No matches. Clear the search or select all servers.';
  $('.more').hidden = matches.length <= max;
}
function showDiscovery() {
  const initial = Number($('[data-initial]').textContent);
  const eager = Number($('[data-eager]').textContent);
  for (let i = 0; i < eager; i++) {
    const cell = document.createElement('span');
    if (i < initial) cell.className = 'lit';
    $('.matrix').append(cell);
  }
  const example = [
    [
      'unifi_tool_index',
      'Search for devices. The index returns unifi_list_devices and tells the agent to use unifi_read.',
    ],
    [
      'unifi_read',
      'Run unifi_list_devices with status set to offline. The client still lists just ' +
        initial +
        ' tools.',
    ],
  ];
  function select(i) {
    $$('.steps button').forEach((button, n) => button.setAttribute('aria-pressed', n === i));
    $('#helper').textContent = example[i][0];
    $('#helper-copy').textContent = example[i][1];
  }
  $$('.steps button').forEach((button, i) => (button.onclick = () => select(i)));
  select(0);
}

showDiscovery();

async function loadTools() {
  const data = await fetchJSON('/data/tools.json');
  if (!data || !Object.keys(names).every((id) => Array.isArray(data[id]))) {
    $('.directory').open = true;
    return;
  }
  $$('[data-filter]').forEach((link) => (link.onclick = () => apply(link.dataset.filter)));
  for (const [id, title] of [['', 'All'], ...Object.entries(names)]) {
    const btn = document.createElement('button');
    btn.textContent = title + (id ? ' ' + data[id].length : '');
    btn.dataset.name = id;
    btn.onclick = () => apply(id);
    $('.filters').append(btn);
  }
  // Interleave servers so the first results show more than one product.
  const longest = Math.max(...Object.values(data).map((d) => d.length));
  for (let i = 0; i < longest; i++) {
    for (const id of Object.keys(names)) {
      const tool = data[id][i];
      if (tool)
        tools.push({
          ...tool,
          product: id,
          search: [names[id], ...Object.values(tool)].join(' ').toLowerCase(),
        });
    }
  }
  $('.more').onclick = () => {
    max += 10;
    render();
  };
  $('.search input').oninput = () => {
    max = 5;
    render();
  };
  render();
  $('#explorer').hidden = false;
}
loadTools();
const routines = [
  [
    'Network + Protect · 07:00 daily',
    'Check for offline access points and cameras that stopped recording. Tell me what needs attention.',
    'One camera needs a look',
    'All four access points are online. The garage camera is connected, but recording is off. The other three cameras are recording.',
  ],
  [
    'Access · API key required',
    'Our electrician arrives at noon. Check whether the visitor pass is ready and when it expires.',
    'The pass covers the visit',
    'The electrician’s pass is valid today from 11:45 am to 3 pm. It will be active when they arrive at noon.',
  ],
  [
    'Drive · Every Friday',
    'Check my NAS storage pools and disk health. Let me know if I need to make room before the weekend.',
    'The media pool is 91% full',
    'There’s 720 GB left in the 8 TB media pool. All four disks report healthy SMART status.',
  ],
];
const chooseRoutine = (i) => {
  $$('#routines button').forEach((b, j) => b.setAttribute('aria-pressed', i === j));
  const [time, question, title, answer] = routines[i];
  $('.brief .eyebrow').textContent = 'Example · ' + time;
  $('.brief blockquote').textContent = '“' + question + '”';
  $('.reply strong').textContent = title;
  $('.reply p').textContent = answer;
};
$$('#routines button').forEach((b, i) => (b.onclick = () => chooseRoutine(i)));
chooseRoutine(0);
