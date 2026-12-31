var EXPECTED_PACKAGE_NAMES = [
  'unifi-access-mcp',
  'unifi-api-server',
  'unifi-drive-mcp',
  'unifi-innerspace-mcp',
  'unifi-mcp-relay',
  'unifi-network-mcp',
  'unifi-protect-mcp',
  'unifi-sitemanager-mcp'
];

var copyResetTimers = new WeakMap();

function activateTab(tab) {
  var tabList = tab.closest('[role="tablist"]');
  if (!tabList) return;

  var tabs = Array.from(tabList.querySelectorAll('[role="tab"]'));
  tabs.forEach(function (candidate) {
    var selected = candidate === tab;
    var panelId = candidate.getAttribute('aria-controls');
    var panel = panelId ? document.getElementById(panelId) : null;

    candidate.setAttribute('aria-selected', selected ? 'true' : 'false');
    candidate.tabIndex = selected ? 0 : -1;

    if (panel) {
      panel.hidden = !selected;
      panel.classList.toggle('active', selected);
    }
  });
}

function copyWithTextarea(text) {
  var previouslyFocused = document.activeElement;
  var textarea = document.createElement('textarea');
  textarea.value = text;
  textarea.setAttribute('readonly', '');
  textarea.style.position = 'fixed';
  textarea.style.opacity = '0';
  document.body.appendChild(textarea);
  textarea.select();

  var copied = false;
  try {
    copied = document.execCommand('copy');
  } catch (error) {
    copied = false;
  } finally {
    textarea.remove();
    if (previouslyFocused && previouslyFocused.isConnected && typeof previouslyFocused.focus === 'function') {
      previouslyFocused.focus({ preventScroll: true });
    }
  }

  return copied;
}

function getCopyStatus(button) {
  var status = button.parentElement && button.parentElement.querySelector('[data-copy-status]');
  if (status) return status;

  status = document.createElement('span');
  status.setAttribute('data-copy-status', '');
  status.setAttribute('role', 'status');
  status.setAttribute('aria-live', 'polite');
  status.style.position = 'absolute';
  status.style.width = '1px';
  status.style.height = '1px';
  status.style.padding = '0';
  status.style.margin = '-1px';
  status.style.overflow = 'hidden';
  status.style.clip = 'rect(0, 0, 0, 0)';
  status.style.whiteSpace = 'nowrap';
  status.style.border = '0';
  button.insertAdjacentElement('afterend', status);
  return status;
}

async function copyPanelCode(button) {
  var panel = button.closest('[data-install-panel]');
  var code = panel && panel.querySelector('code');
  if (!code) return;

  var copied = false;
  if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
    try {
      await navigator.clipboard.writeText(code.innerText);
      copied = true;
    } catch (error) {
      copied = copyWithTextarea(code.innerText);
    }
  } else {
    copied = copyWithTextarea(code.innerText);
  }

  if (!copied) return;

  var status = getCopyStatus(button);
  var previousTimer = copyResetTimers.get(button);
  if (previousTimer) window.clearTimeout(previousTimer);

  button.classList.add('copied');
  status.textContent = 'Copied';
  copyResetTimers.set(button, window.setTimeout(function () {
    button.classList.remove('copied');
    status.textContent = '';
    copyResetTimers.delete(button);
  }, 1800));
}

function isCount(value) {
  return Number.isSafeInteger(value) && value >= 0;
}

// Never show a partial download total under a label promising the full set.
function completeTotal(section, names) {
  if (!isCount(section?.total) || !section.packages || Array.isArray(section.packages)) return false;
  var packages = section.packages;
  return Object.keys(packages).length === names.length &&
    names.every(function (name) { return isCount(packages[name]); }) &&
    names.reduce(function (sum, name) { return sum + packages[name]; }, 0) === section.total;
}

function updateMetric(name, count, timestamp, people) {
  var time = document.querySelector('[data-updated="' + name + '"]');
  if (!time || typeof timestamp !== 'string') return;
  var date = new Date(timestamp);
  if (Number.isNaN(date.getTime()) || date.getTime() <= Date.parse(time.dateTime)) return;
  var iso = date.toISOString();
  if (timestamp !== iso && timestamp !== iso.replace('.000Z', 'Z')) return;

  setText('[data-stat="' + name + '"]', count.toLocaleString());
  if (people !== undefined) setText('[data-stat="contributors"]', people.toLocaleString());
  time.dateTime = timestamp;
  time.textContent = date.toLocaleDateString('en-US', {
    month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC'
  }) + ' · ' + iso.slice(11, 16) + ' UTC';
}

async function refreshProjectStats() {
  if (!document.querySelector('[data-project-stats]') || location.origin !== 'https://unifimcp.com') return;
  var project = await fetchJSON('https://api.chriskirby.net/v1/projects/unifi-mcp', {
    credentials: 'omit', referrerPolicy: 'no-referrer'
  });
  if (project?.repo !== 'sirkirby/unifi-mcp') return;

  // Each source keeps its own last successful reading, including its timestamp.
  var pypi = project.downloads?.pypi;
  if (pypi?.days === 30 && completeTotal(pypi, EXPECTED_PACKAGE_NAMES)) {
    updateMetric('python', pypi.total, pypi.updated);
  }
  var containers = project.downloads?.containers;
  if (containers && containers.days == null && completeTotal(containers, EXPECTED_PACKAGE_NAMES.concat('unifi-mcp'))) {
    updateMetric('containers', containers.total, containers.updated);
  }
  var community = project.community;
  if (community?.days === 90 && isCount(community.merged) && isCount(community.people) &&
      community.people <= community.merged && (community.people > 0 || community.merged === 0)) {
    updateMetric('community', community.merged, community.updated, community.people);
  }
}

function setText(selector, text) {
  document.querySelectorAll(selector).forEach(function (node) {
    node.textContent = text;
  });
}

function formatStars(value) {
  return '★ ' + new Intl.NumberFormat().format(value);
}

async function fetchJSON(url, options) {
  try {
    var response = await fetch(url, { headers: { Accept: 'application/json' }, ...options });
    if (!response.ok) return null;
    return await response.json();
  } catch (error) {
    return null;
  }
}

async function refreshStars() {
  var node = document.querySelector('[data-stars]');
  if (!node) return;

  var repository = await fetchJSON('https://api.github.com/repos/sirkirby/unifi-mcp');
  if (!repository || !Number.isSafeInteger(repository.stargazers_count) || repository.stargazers_count < 0) return;

  var count = repository.stargazers_count;
  var text = formatStars(count);
  if (node.textContent !== text) node.textContent = text;
  try {
    localStorage.setItem('unifimcp.githubStars', String(count));
  } catch { /* The live count still works without storage. */ }
}

async function refreshPackageVersions() {
  if (!document.querySelector('[data-pkg-version], [data-npm-version]')) return;

  var requests = EXPECTED_PACKAGE_NAMES.map(async function (packageName) {
    var result = await fetchJSON('https://pypi.org/pypi/' + packageName + '/json');
    if (result && result.info && typeof result.info.version === 'string' && result.info.version) {
      setText('[data-pkg-version="' + packageName + '"]', 'v' + result.info.version);
    }
  });

  requests.push((async function () {
    var result = await fetchJSON('https://registry.npmjs.org/unifi-mcp-worker/latest');
    if (result && typeof result.version === 'string' && result.version) {
      setText('[data-npm-version="unifi-mcp-worker"]', 'v' + result.version);
    }
  })());

  await Promise.all(requests);
}

document.querySelectorAll('[data-install-tab]').forEach(function (tab) {
  tab.addEventListener('click', function () {
    activateTab(tab);
  });

  tab.addEventListener('keydown', function (event) {
    var tabs = Array.from(tab.closest('[role="tablist"]').querySelectorAll('[role="tab"]'));
    var index = tabs.indexOf(tab);
    var target = null;

    if (event.key === 'ArrowRight') target = tabs[(index + 1) % tabs.length];
    if (event.key === 'ArrowLeft') target = tabs[(index - 1 + tabs.length) % tabs.length];
    if (event.key === 'Home') target = tabs[0];
    if (event.key === 'End') target = tabs[tabs.length - 1];
    if (event.key === 'Enter' || event.key === ' ') target = tab;
    if (!target) return;

    event.preventDefault();
    activateTab(target);
    target.focus();
  });
});

document.querySelectorAll('[data-copy]').forEach(function (button) {
  button.addEventListener('click', function () {
    copyPanelCode(button);
  });
});

refreshProjectStats();

refreshStars();
refreshPackageVersions();

// Keep shared links to a specific install tab or panel usable.
function revealInstallMethod() {
  var target = document.getElementById(location.hash.slice(1));
  if (!target) return;
  var tab = target.hasAttribute('data-install-tab') ? target :
    document.getElementById(target.getAttribute('aria-labelledby'));
  if (tab && tab.hasAttribute('data-install-tab')) {
    activateTab(tab);
    document.getElementById('install').scrollIntoView();
  }
}
window.addEventListener('hashchange', revealInstallMethod);
revealInstallMethod();
