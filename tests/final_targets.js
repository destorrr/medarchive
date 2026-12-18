() => {
  const issues = [], modal = document.querySelector('dialog:modal');
  const root = modal || document;
  const visible = el => el.checkVisibility({visibilityProperty:true}) && el.getBoundingClientRect().width > 1;
  const targets = [...root.querySelectorAll('a[href],button,input,textarea,select,summary')].filter(visible);
  if (modal) {
    const rect = modal.getBoundingClientRect();
    if (rect.left < -1 || rect.top < -1 || rect.right > innerWidth+1 || rect.bottom > innerHeight+1 ||
        modal.scrollWidth > modal.clientWidth+1) issues.push(['dialog bounds',rect.toJSON(),modal.scrollWidth,modal.clientWidth,modal.scrollHeight]);
  }
  const restore = new Map();
  for (const el of targets) {
    if (el.matches('.skip-link')) continue;
    const name = el.id || el.name || el.textContent.trim().slice(0, 32);
    if (el.matches('.btn, button, summary') &&
        (el.scrollWidth > el.clientWidth+1 || el.scrollHeight > el.clientHeight+1)) issues.push([name,'text clipped']);
    if (el.matches(':disabled')) continue;
    for (let p = el.parentElement; p; p = p.parentElement) {
      if (!restore.has(p)) restore.set(p, [p.scrollLeft, p.scrollTop]);
    }
    el.scrollIntoView({block:'center', inline:'center', behavior:'instant'});
    const r = el.getBoundingClientRect();
    if (r.left < -1 || r.right > innerWidth+1 || r.top < -1 || r.bottom > innerHeight+1 ||
        !el.contains(document.elementFromPoint(r.x+r.width/2, r.y+r.height/2))) issues.push([name,'unreachable']);
  }
  for (const [el, [x, y]] of restore) {
    el.scrollLeft = x;
    el.scrollTop = y;
  }
  return issues;
}
