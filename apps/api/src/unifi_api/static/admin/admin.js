// Attach the admin Bearer key to every HTMX request.
document.body.addEventListener('htmx:configRequest', function (ev) {
  var key = localStorage.getItem('admin_bearer_key');
  if (key) ev.detail.headers['Authorization'] = 'Bearer ' + key;
});

// On 401/403 from any HTMX response, clear storage and redirect to login.
document.body.addEventListener('htmx:responseError', function (ev) {
  var status = ev.detail.xhr.status;
  if (status === 401 || status === 403) {
    localStorage.removeItem('admin_bearer_key');
    window.location.href = '/admin/login';
  }
});

// Restore stored theme on load (auto / light / dark).
(function () {
  var root = document.documentElement;
  var stored = localStorage.getItem('admin_theme');
  if (stored) root.setAttribute('data-theme', stored);
})();

// Theme toggle button cycles auto -> light -> dark -> auto.
document.addEventListener('click', function (ev) {
  if (!ev.target || ev.target.id !== 'theme-toggle') return;
  var root = document.documentElement;
  var current = root.getAttribute('data-theme') || 'auto';
  var next = current === 'auto' ? 'light' : current === 'light' ? 'dark' : 'auto';
  root.setAttribute('data-theme', next);
  localStorage.setItem('admin_theme', next);
});

// A form takes a secret typed in, or chosen from the vault. The unused one is switched off, so it is not sent.
document.addEventListener('click', function (ev) {
  var button = ev.target.closest && ev.target.closest('[data-secret-from]');
  if (!button) return;
  var box = button.closest('[data-secret]');
  var fromVault = button.getAttribute('data-secret-from') === 'vault';
  var typed = box.querySelector('[data-typed]');
  var chosen = box.querySelector('[data-from-vault]');
  typed.hidden = typed.disabled = fromVault;
  chosen.hidden = !fromVault;
  chosen.textContent = fromVault ? 'Reading 1Password…' : '';
});

// HTMX drops the body of a refused save. Show the reason in the form it belongs to.
document.body.addEventListener('htmx:afterRequest', function (ev) {
  var form = ev.detail.elt;
  if (!form || form.tagName !== 'FORM') return;
  var old = form.querySelector('[data-refused]');
  if (old) old.remove();
  if (ev.detail.successful) return;
  var reason = 'The server did not answer.';
  try {
    var body = JSON.parse(ev.detail.xhr.responseText);
    if (typeof body.detail === 'string') reason = body.detail;
    else if (body.detail && typeof body.detail.message === 'string') reason = body.detail.message;
    else reason = 'The server refused this. Check the fields.';
  } catch (_) { /* not our JSON */ }
  var note = document.createElement('p');
  note.className = 'error';
  note.setAttribute('role', 'alert');
  note.setAttribute('data-refused', '');
  note.textContent = reason;
  form.appendChild(note);
});
