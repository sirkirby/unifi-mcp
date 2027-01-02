// Only the homepage loads this script. All examples run locally.
const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));

// Preserve direct links to each setup and to individual local installation methods.
const pathLinks = $$('.path-picker a');
function choosePath(id) {
  for (const link of pathLinks) {
    const panel = $(link.hash);
    const active = panel.id === id;
    panel.hidden = !active;
    link.setAttribute('aria-current', active);
  }
}
function readLocation() {
  const target = document.getElementById(location.hash.slice(1));
  const panel = target?.closest('.path-body');
  if (!panel) {
    // Remember the selected setup even for history entries like / and #tools.
    if (history.state?.setupPath) choosePath(history.state.setupPath);
    else history.replaceState({...history.state, setupPath: $('.path-body:not([hidden])').id}, '');
    return;
  }
  choosePath(panel.id);
  if (target !== panel) {
    revealInstallMethod();
  } else {
    $('.path-picker').scrollIntoView({block:'start'});
  }
}
for (const link of pathLinks) {
  link.onclick = event => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (location.hash !== link.hash) history.pushState({setupPath: link.hash.slice(1)}, '', link.hash);
    choosePath(link.hash.slice(1));
  };
}
choosePath('relay');
window.addEventListener('hashchange', readLocation);
readLocation();

const levels = [0, 0];
const labels = ['Only look', 'Ordinary changes', 'Everything'];
const examples = ['List devices', 'Rename a device', 'Restart a device'];
// The previews use the steps in apps/worker/src/lib/bots.mjs and never collect credentials.
const bots = [
  {
    id: 'chatgpt', name: 'ChatGPT', menu: 'Plugins → Add → Add custom MCP server',
    fields: [['Name', 'UniFi'], ['Connection', 'https://relay.example/oauth/mcp']],
    hint: 'Read and accept the warning for your own relay.',
    action: 'Create as a plugin', next: 'Continue',
    title: 'Plugin created', prompt: 'Choose Continue in ChatGPT to sign in to your relay.',
  },
  {
    id: 'claude', name: 'Claude', menu: 'Connectors → Add → Add custom connector',
    fields: [['Name', 'UniFi'], ['Connector URL', 'https://relay.example/oauth/mcp']],
    hint: 'Claude Duet uses the same connector. Add it, then choose Connect.',
    action: 'Add connector', next: 'Connect',
    title: 'UniFi added to Connectors', prompt: 'Open the UniFi connector in Claude and choose Connect to start sign-in.',
  },
  {
    id: 'grok', name: 'Grok Bot', menu: 'Desktop → Connect apps → Add a custom connector',
    fields: [['Name', 'UniFi'], ['Type', 'Remote HTTPS'], ['Server URL', 'https://relay.example/oauth/mcp']],
    hint: 'Leave headers, client ID and secret empty.',
    action: 'Add plugin',
  },
  {
    id: 'muse', name: 'Muse', menu: 'New chat → Built-in Custom Connector',
    fields: [],
    hint: 'Send the full instructions from the wizard. Muse offers to start the connector for you.',
    action: 'Send sample message', next: 'Connect',
    title: 'Muse offers to connect', prompt: '“I can add UniFi with the built-in Custom Connector. Would you like to sign in now?”',
  },
];
const botButtons = [];
let botIndex = 0;
let pairing = 0;
const connectorViews = bots.map((bot, index) => {
  const view = document.createElement('div');
  const heading = document.createElement('strong');
  heading.textContent = bot.menu;
  view.append(heading);
  for (const [key, value] of bot.fields) {
    const row = document.createElement('div');
    row.className = 'sample-row';
    row.innerHTML = '<span>' + key + '</span><code>' + value + '</code>';
    view.append(row);
  }
  if (bot.id === 'muse') {
    view.insertAdjacentHTML('beforeend', '<blockquote>“Use your built-in Custom Connector to add UniFi at https://relay.example/oauth/mcp. I’ll enter the code in my browser.”</blockquote>');
  }
  const hint = document.createElement('p');
  hint.textContent = bot.hint;
  view.append(hint);
  $('#bot-guide').append(view);
  const button = document.createElement('button');
  button.textContent = bot.name;
  $('.bot-picker').append(button);
  botButtons.push(button);
  button.onclick = () => {
    if (botIndex === index) return;
    levels[1] = 0;
    botIndex = index;
    checkLimits();
  };
  return view;
});

// Stack inactive screens in the same grid cell. The longest screen sets the
// height for this viewport. Only the active screen is visible or interactive.
function displayScreen(screens, active) {
  screens.forEach((screen, i) => { screen.toggleAttribute('inert', i !== active); });
}
function showPairing(index) {
  pairing = index;
  const bot = bots[botIndex];
  const name = bot.name;
  $('.pairing').dataset.provider = bot.id;
  botButtons.forEach((button,i) => button.setAttribute('aria-pressed', botIndex === i));
  displayScreen(connectorViews, botIndex);
  displayScreen($$('.pair-screen'), index);
  $('#bot-name').textContent = name;
  $('#pair-phase').textContent = ['Sample connector', 'Connect', 'Sign in', 'Review access', 'Connected · Demo'][index];
  $('#connector-title').textContent = bot.title || '';
  $('#connector-next').textContent = bot.prompt || '';
  $('#pair-request').textContent = labels[levels[1]];
  $('#pair-home').textContent = labels[levels[0]];
  $('#pair-review').textContent = name + ' in Network · ' + labels[Math.min(...levels)] +
    '. Approve only if the bot and access match what you chose.';
  $('#pair-success').textContent = name + ' is paired in this example.';
  $('#pair-test').textContent = 'Ask ' + name + ' “Which access points are online?”';
  $('#pair-advance').textContent = [bot.action, bot.next, 'Review access', 'Approve sample connection', 'Try again'][index];
}
$('#pair-advance').onclick = () => {
  // Grok Bot goes straight from Add plugin to sign-in.
  showPairing(pairing === 0 && !bots[botIndex].next ? 2 : (pairing + 1) % 5);
};

const homeButtons = $$('.home-nav button');
let homeStep = 0;
function showHome(index) {
  homeStep = index;
  const screen = Math.min(index, 2);
  homeButtons.forEach((b,i) => b.setAttribute('aria-pressed', screen === i));
  displayScreen($$('.home-screen'), screen);
  $('#home-status').textContent = index === 3
    ? 'Connected · Return to the wizard to confirm.'
    : 'Waiting for the home code';
  $('#home-advance').textContent = ['Add sample console', 'Use this limit', 'Use sample home code', 'Try again'][index];
}
homeButtons.forEach((b,i) => b.onclick = () => showHome(i));
$('#home-advance').onclick = () => showHome((homeStep + 1) % 4);
showHome(0);

function checkLimits() {
  const name = bots[botIndex].name;
  const [home, bot] = levels;
  const allowed = Math.min(home, bot);
  const by = home === bot ? 'Both settings apply' : home < bot ? 'Home sets the lower limit' : name + ' has the lower limit';
  showPairing(0);
  for (const group of $$('.level')) {
    const index = Number(group.dataset.level);
    group.querySelector('strong').textContent = index ? name + ' · Bot access' : 'Home · Network limit';
    group.querySelectorAll('button').forEach((button, i) =>
      button.setAttribute('aria-pressed', levels[index] === i));
  }
  $('#limit-note').textContent = by + '. Effective access: ' + labels[allowed] + '.';
  $('#outcomes').innerHTML = examples.map((action, i) =>
    '<div>' + action + (i <= allowed ? '<b>✓ Within limits</b>' : '<span>× Restricted</span>') + '</div>'
  ).join('');
}
function addLimit(parent, index) {
  const group = document.createElement('div');
  group.className = 'level';
  group.dataset.level = index;
  group.innerHTML = '<strong></strong><div class="seg" role="group" aria-label="' +
    (index ? 'Bot access' : 'Home limit for Network') + '"></div>';
  labels.forEach((label, i) => {
    const button = document.createElement('button');
    button.textContent = label;
    button.onclick = () => { levels[index] = i; checkLimits(); };
    group.lastChild.append(button);
  });
  $(parent).append(group);
}
addLimit('#home-choice', 0);
addLimit('#bot-choice', 1);
addLimit('#limits', 0);
addLimit('#limits', 1);

checkLimits();

const pages = $$('.setup-slide');
const guideSteps = $$('.setup-nav button');
let current = 0;
function guide(index) {
  current = index;
  displayScreen(pages, index);
  guideSteps.forEach((button, i) => button.setAttribute('aria-pressed', i === index));
  $('#previous-step').disabled = index === 0;
  $('#next-step').textContent = index + 1 < pages.length ? guideSteps[index+1].textContent + ' →' : 'Back to start';
}
guideSteps.forEach((button, i) => { button.onclick = () => guide(i); });
$('#previous-step').onclick = () => guide(current - 1);
$('#next-step').onclick = () => guide((current + 1) % pages.length);
guide(0);
$('.walkthrough').classList.add('ready');

const clients = [
  {hostname:'office-laptop', mac:'02:00:00:00:00:01'},
  {hostname:'studio-speaker', mac:'02:00:00:00:00:02'},
];
let format = 0;
function example() {
  const limit = Number($('#amount').value);
  const items = clients.slice(0, limit);
  const requests = [
    'curl -s "$API_URL/v1/sites/default/clients?limit=' + limit + '" \\\n  -H "Authorization: Bearer $API_KEY"',
    ['query {', '  network {', '    clients(controller: "<id>", limit: ' + limit + ') {',
      '      items { hostname mac }', '    }', '  }', '}'].join('\n'),
    JSON.stringify({tool:'unifi_list_clients', arguments:{limit, fields:'hostname,mac'}}, null, 2),
  ];
  const responses = [
    {items, next_cursor: limit === 1 ? '<next page cursor>' : null},
    {data:{network:{clients:{items}}}},
    {success:true, clients:items, site:'default', filter_type:'all', search:null, fields:'hostname,mac',
     total_count:clients.length, returned_count:limit, count:limit, limit},
  ];
  const notes = [
    'One registered controller. Set API_URL to your server address and API_KEY to a read-scoped key.',
    'POST /v1/graphql with a read-scoped key. Replace <id> with your registered controller ID.',
    'Pass these arguments to unifi_read on a single-console Network MCP server.',
  ];
  const explanations = [
    'Excerpt showing two fields per client. ' + (limit === 1 ? 'Pass the returned cursor to get the next client.' : 'A null cursor marks the last page.'),
    'The selection asks for just hostname and MAC address. The result follows the query structure.',
    'Below the clients, total_count shows all matches and returned_count shows how many came back.',
  ];
  $$('#code-tabs button').forEach((b,i) => b.setAttribute('aria-pressed', format === i));
  $('#snippet').textContent = requests[format];
  $('#explain').textContent = notes[format];
  $('#result').textContent = JSON.stringify(responses[format], null, 2);
  $('#result').scrollTop = $('#snippet').scrollTop = 0;
  $('#result-count').textContent = ['REST','GraphQL','MCP'][format] + ' · ' + limit + ' of 2 clients';
  $('#response-note').textContent = explanations[format];
}
$$('#code-tabs button').forEach((button,i) => button.onclick = () => { format = i; example(); });
$('#amount').onchange = example;
example();
$$('.copy').forEach(
  (b) =>
    (b.onclick = async () => {
      const target = b.closest('.terminal') ? $('#snippet') : b.closest('.cmd').querySelector('code');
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
  tools = [],
  exactName = null;
function apply(product, query = $('.search input').value, exact = false) {
  exactName = exact ? query : null;
  filter = product;
  max = 5;
  $('.search input').value = query;
  render();
}
function render() {
  const q = $('.search input').value.trim().toLowerCase();
  const matches = tools.filter((t) => (!filter || filter === t.product) && (exactName ? t.name === exactName : t.search.includes(q)));
  if (q) matches.sort((a, b) => Number(b.name.includes(q)) - Number(a.name.includes(q)));
  $('#matches').textContent = matches.length + (matches.length === 1 ? ' tool' : ' tools');
  $$('.filters button').forEach((b) => b.setAttribute('aria-pressed', filter === b.dataset.name));
  const results = $('#results');
  results.replaceChildren();
  for (const { product, name, title, action, summary } of matches.slice(0, max)) {
    const d = document.createElement('details');
    d.dataset.name = product;
    d.open = name === exactName;
    d.innerHTML = '<summary><small></small><span><strong></strong><code></code></span><b></b></summary><p></p><a></a>';
    d.querySelector('small').textContent = names[product];
    d.querySelector('strong').textContent = title;
    d.querySelector('code').textContent = name;
    d.querySelector('b').textContent = action;
    d.querySelector('p').textContent = summary;
    const guide = d.querySelector('a');
    guide.href = 'https://github.com/sirkirby/unifi-mcp/blob/main/apps/' + product + '/docs/tools.md';
    guide.textContent = 'Open ' + names[product] + ' catalog ↗';
    results.append(d);
  }
  if (!matches.length) results.textContent = 'No matches. Try another term or reset the search.';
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
  $('.search').insertAdjacentHTML('beforeend', '<button class="reset-search">Reset</button>');
  $('.reset-search').onclick = () => apply('', '');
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
    exactName = null;
    max = 5;
    render();
  };
  render();
  $('#explorer').hidden = false;
}
loadTools();
