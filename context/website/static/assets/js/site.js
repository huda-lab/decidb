// DeciDB pages: the theme switch, the header's keyboard and focus rules, copy buttons on code blocks and the filters
// on the examples index. Nothing here moves on scroll. The switch, the copy buttons and the filters stay hidden without
// script.
(() => {
  // the theme: light by default; the script in the page's head has set data-theme from the stored choice
  const root = document.documentElement;
  const toggles = [...document.querySelectorAll('[data-theme-toggle]')];
  const meta = document.querySelector('meta[name="theme-color"]');
  const sync = () => {
    toggles.forEach(b => b.setAttribute('aria-pressed', String(root.dataset.theme === 'dark')));
    if (meta) meta.content = getComputedStyle(root).getPropertyValue('--bg').trim();
  };
  toggles.forEach(b => {
    b.hidden = false;
    b.addEventListener('click', () => {
      root.dataset.theme = root.dataset.theme === 'dark' ? 'light' : 'dark';
      try { localStorage.setItem('decidb-theme', root.dataset.theme); } catch { /* private mode: this page only */ }
      sync();
    });
  });
  sync();

  // the phone and tablet sheet: its button opens it and becomes a cross; while it is open the page behind it is inert,
  // focus starts on its first link, and Tab goes round the sheet and its button. A tap on a link closes it, so the
  // page it leads to is never left under the sheet.
  const wide = matchMedia('(min-width: 900px)');
  const nav = document.querySelector('.nav');
  const navToggle = nav.querySelector('.nav__toggle');
  const icon = navToggle.querySelector('path'), bars = icon.getAttribute('d');
  const behind = document.querySelectorAll('body > main, body > footer');
  const stops = () => [...nav.querySelectorAll('.nav__links :is(a, button), .nav__actions :is(a, button)')]
    .filter(el => !el.hidden && el.getClientRects().length);
  const isOpen = () => nav.classList.contains('is-open');
  const setOpen = open => {
    nav.classList.toggle('is-open', open);
    document.body.classList.toggle('nav-locked', open);
    navToggle.setAttribute('aria-expanded', String(open));
    icon.setAttribute('d', open ? 'M4 4l10 10M14 4L4 14' : bars);
    behind.forEach(el => { el.inert = open; });
    if (open) stops()[0]?.focus();
  };
  navToggle.addEventListener('click', () => setOpen(!isOpen()));
  nav.addEventListener('click', e => { if (isOpen() && e.target.closest('a[href]')) setOpen(false); });
  wide.addEventListener('change', e => { if (e.matches && isOpen()) setOpen(false); });
  nav.addEventListener('keydown', e => {
    if (e.key !== 'Tab' || !isOpen()) return;
    const ring = [navToggle, ...stops()];
    const at = ring.indexOf(document.activeElement);
    if (at < 0) return;
    e.preventDefault();
    ring[(at + (e.shiftKey ? ring.length - 1 : 1)) % ring.length].focus();
  });

  // Desktop opens the panel on hover or focus. The mobile menu shows both links directly.
  const items = [...nav.querySelectorAll('.nav__item')].filter(i => i.querySelector('.nav__menu'));
  items.forEach(item => {
    item.addEventListener('pointerenter', () => item.classList.remove('is-shut'));
    item.addEventListener('focusout', e => { if (!item.contains(e.relatedTarget)) item.classList.remove('is-shut'); });
  });
  addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    if (isOpen()) { setOpen(false); navToggle.focus(); }
    else if (wide.matches) items.filter(i => i.matches(':hover, :focus-within')).forEach(i => {
      if (i.querySelector('.nav__menu').contains(document.activeElement)) i.querySelector('.nav__link').focus();
      i.classList.add('is-shut');
    });
  });

  // the menu beside a reading page: as the page scrolls, the section being read is marked (aria-current) and kept in
  // view inside the list. Above the article, on a phone or a tablet, the list starts closed.
  const toc = document.querySelector('.toc');
  if (toc) {
    const list = toc.querySelector('details');
    const sidebar = matchMedia('(min-width: 1024px)');
    const fit = () => { list.open = sidebar.matches; };
    list.addEventListener('click', e => {
      if (!sidebar.matches && e.target.closest('a')) list.open = false;
    });
    sidebar.addEventListener('change', fit);
    fit();
    const links = [...toc.querySelectorAll('a[href^="#"]')];
    const targets = links.map(a => document.getElementById(decodeURIComponent(a.hash.slice(1))));
    const header = document.querySelector('.nav');
    let current = -1, queued = false;
    const mark = i => {
      if (i === current) return;
      current = i;
      links.forEach((a, k) => { if (k === i) a.setAttribute('aria-current', 'true'); else a.removeAttribute('aria-current'); });
      const a = links[i];
      if (!a) return;
      // the list scrolls on its own when it is taller than the screen; the page is never moved for it
      if (toc.scrollHeight > toc.clientHeight) {
        const top = a.offsetTop, bottom = top + a.offsetHeight;
        if (top < toc.scrollTop + 24) toc.scrollTop = top - 24;
        else if (bottom > toc.scrollTop + toc.clientHeight - 24) toc.scrollTop = bottom - toc.clientHeight + 24;
      }
    };
    const update = () => {
      queued = false;
      // the section whose top has passed a line a quarter of the way down the screen, under the header
      const line = (header ? header.offsetHeight : 0) + innerHeight * 0.25;
      let i = 0;
      targets.forEach((t, k) => { if (t && t.getBoundingClientRect().top <= line) i = k; });
      // at the foot of the page the last sections may be too short to reach the line: the last one is being read
      if (innerHeight + scrollY >= document.documentElement.scrollHeight - 4) i = targets.length - 1;
      mark(i);
    };
    addEventListener('scroll', () => { if (!queued) { queued = true; requestAnimationFrame(update); } }, { passive: true });
    addEventListener('resize', update);
    update();
  }

  // Reuse the column headings as labels when reference rows stack on narrow screens.
  document.querySelectorAll('.reference table').forEach(table => {
    const headings = table.tHead.rows[0].cells;
    for (const row of table.tBodies[0].rows) {
      for (const cell of row.cells) cell.dataset.label = headings[cell.cellIndex].textContent;
    }
    table.parentElement.classList.add('stackable');
  });

  // one polite live region says what a copy button did, for screen readers
  let said = null;
  const say = text => {
    if (!said) { said = document.createElement('p'); said.className = 'sr-only'; said.setAttribute('aria-live', 'polite'); document.body.append(said); }
    said.textContent = '';
    setTimeout(() => { said.textContent = text; }, 50);
  };
  // each copy button is named by its block and the heading it sits under ("Copy SQL: Keyed decisions", "... 2")
  if (navigator.clipboard) {
    let heading = '', count = 0;
    document.querySelectorAll('main :is(h1, h2, h3, .code)').forEach(el => {
      if (!el.classList.contains('code')) { heading = el.textContent.replace(/\s+/g, ' ').trim(); count = 0; return; }
      const btn = el.querySelector('.code__copy');
      if (!btn) return;
      const title = el.querySelector('.code__title')?.textContent || 'code';
      count += 1;
      const label = `${title}${heading ? `: ${heading}` : ''}${count > 1 ? ` ${count}` : ''}`;
      btn.hidden = false;
      btn.setAttribute('aria-label', `Copy ${label}`);
      btn.addEventListener('click', async () => {
        try {
          await navigator.clipboard.writeText(el.querySelector('textarea')?.value ?? el.querySelector('pre code').textContent);
          btn.textContent = 'Copied';
          say(`${label} copied to the clipboard`);
        } catch {
          btn.textContent = 'Select and copy';
          say('Copy failed: select the code and copy it');
        }
        setTimeout(() => { btn.textContent = 'Copy'; }, 1600);
      });
    });
  }

  const bar = document.querySelector('.filters');
  if (!bar) return;
  bar.hidden = false;
  const buttons = [...bar.querySelectorAll('.filter')];
  const rows = [...document.querySelectorAll('.ex-list > li')];
  function restoreFilter() {
    const key = new URL(location.href).searchParams.get('filter');
    const selected = buttons.find(b => b.dataset.filter === key) || buttons[0];
    buttons.forEach(b => b.setAttribute('aria-pressed', String(b === selected)));
    rows.forEach(li => {
      li.hidden = selected.dataset.filter !== 'all' && !li.dataset.tags.split(' ').includes(selected.dataset.filter);
    });
    document.querySelectorAll('.ex-group').forEach(g => { g.hidden = !g.querySelector('.ex-list > li:not([hidden])'); });
  }
  buttons.forEach(btn => btn.addEventListener('click', () => {
    const url = new URL(location.href);
    if (btn.dataset.filter === 'all') url.searchParams.delete('filter');
    else url.searchParams.set('filter', btn.dataset.filter);
    history.replaceState(history.state, '', url);
    restoreFilter();
  }));
  restoreFilter();
})();
