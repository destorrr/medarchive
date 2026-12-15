// Supplement P07 geometry.js.txt. A target outside a scroll region must be
// reachable after scrolling that region, with a visible keyboard indicator.
() => {
  const issues = [];
  const visible = el => el.checkVisibility({visibilityProperty: true}) &&
    el.getBoundingClientRect().width > 1 && el.getBoundingClientRect().height > 1;
  const all = selector => [...document.querySelectorAll(selector)].filter(visible);
  const name = el => el.id || el.name || el.textContent.trim().slice(0, 40);
  const fail = (el, issue) => issues.push([name(el), issue]);
  const region = '.table-wrap, .dashboard-table-wrap, .receipt-table-wrap';
  const targets = all('a[href], button, input, select, textarea, summary, [tabindex="0"]');
  const luminance = color => {
    const [r, g, b] = color.match(/[\d.]+/g).slice(0, 3).map(n => {
      const c = n / 255;
      return c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4;
    });
    return .2126 * r + .7152 * g + .0722 * b;
  };
  for (const el of all('.workspace-account a, .badge, .co-tag, .admin-v6-tag, .btn')) {
    let owner = el;
    while (owner.parentElement && getComputedStyle(owner).backgroundColor === 'rgba(0, 0, 0, 0)') {
      owner = owner.parentElement;
    }
    const a = luminance(getComputedStyle(el).color), b = luminance(getComputedStyle(owner).backgroundColor);
    if ((Math.max(a,b) + .05) / (Math.min(a,b) + .05) < 4.5) fail(el, 'contrast');
  }
  for (const table of all('table')) {
    const box = table.closest(region);
    if (!box || box.scrollWidth <= box.clientWidth + 1) continue;
    if (box.tabIndex !== 0 || !box.ariaLabel || box.role !== 'region' ||
        !['scroll', 'auto'].includes(getComputedStyle(box).overflowX)) fail(table, 'scroll region');
  }
  for (const el of targets) {
    if (el.matches('.skip-link')) continue; // revealed by the initial Tab
    const box = el.closest(region);
    const r = el.getBoundingClientRect();
    if (!box && (r.left < -1 || r.right > innerWidth + 1)) fail(el, 'outside viewport');
    if (el.matches('.btn, button, summary') &&
        (el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1)) fail(el, 'text clipped');
    if (el.matches('.btn') && el.getClientRects().length !== 1) fail(el, 'fragmented');
    for (let parent = el.parentElement; parent; parent = parent.parentElement) {
      const p = parent.getBoundingClientRect(), style = getComputedStyle(parent);
      if (['hidden', 'clip'].includes(style.overflowY) && (r.top < p.top - 2 || r.bottom > p.bottom + 2))
        fail(el, 'vertical clipping');
      if (parent.matches('td, .ma-panel, .ma-filters, .ma-fields, .ma-print-actions') &&
          (r.left < p.left - 2 || r.right > p.right + 2 || r.top < p.top - 2 || r.bottom > p.bottom + 2))
        fail(el, 'outside ' + parent.className);
      if (parent === box) break;
    }
    if (el.matches(':disabled')) continue;
    el.focus({preventScroll: true});
    el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
    const s = getComputedStyle(el), b = el.getBoundingClientRect();
    if (document.activeElement !== el || el.tabIndex < 0 || !el.matches(':focus-visible') ||
        s.outlineStyle === 'none' || parseFloat(s.outlineWidth) < 2) fail(el, 'focus');
    const hit = document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2);
    if (!el.contains(hit)) fail(el, 'occluded');
    if (el.matches('.ma-print-actions a')) {
      for (const x of [b.left + 4, b.right - 4]) {
        for (const y of [b.top + 4, b.bottom - 4]) {
          if (!el.contains(document.elementFromPoint(x, y))) fail(el, 'edge occluded');
        }
      }
    }
    if (box && box !== el) {
      const p = box.getBoundingClientRect();
      if (b.left < p.left - 1 || b.right > p.right + 1) fail(el, 'unreachable in table');
    }
  }
  document.activeElement.blur();
  for (const box of all(region)) box.scrollLeft = 0;
  window.scrollTo(0, 0);
  return issues;
}
