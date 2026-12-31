// Apply the preference before the stylesheet paints, including on 404 and Privacy.
(() => {
  const key = 'unifimcp.appearance';
  const root = document.documentElement;
  const system = matchMedia('(prefers-color-scheme: dark)');
  let choice = 'system';
  try {
    const saved = localStorage.getItem(key);
    if (saved === 'dark' || saved === 'light') choice = saved;
  } catch { /* Storage is optional. */ }

  function paint() {
    const scheme = choice === 'system' ? (system.matches ? 'dark' : 'light') : choice;
    root.dataset.theme = scheme;
    root.dataset.appearance = choice;
    document.querySelector('meta[name="theme-color"]').content = scheme === 'dark' ? '#080f14' : '#f6f9fc';
  }
  paint();
  system.addEventListener('change', paint);
  document.addEventListener('DOMContentLoaded', () => {
    const select = document.querySelector('.appearance select');
    select.value = choice;
    select.onchange = () => {
      choice = select.value;
      paint();
      try {
        if (choice === 'system') localStorage.removeItem(key);
        else localStorage.setItem(key, choice);
      } catch { /* Keep the selection in this page. */ }
    };

    const menu = document.querySelector('.menu');
    menu.hidden = false;
    const close = () => menu.setAttribute('aria-expanded', 'false');
    menu.onclick = () => menu.setAttribute('aria-expanded', menu.getAttribute('aria-expanded') !== 'true');
    document.addEventListener('click', e => {
      if (!menu.contains(e.target)) close();
    });
    document.addEventListener('keydown', e => {
      if (e.key === 'Escape' && menu.getAttribute('aria-expanded') === 'true') {
        close();
        menu.focus();
      }
    });
    document.addEventListener('focusin', e => {
      if (!e.target.closest('.menu, #primary')) close();
    });
  });
})();
