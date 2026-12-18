() => {
  // A label can wrap its input. Measure the caption text itself in that case.
  const form = document.querySelector('form[action="/password/change"]');
  const bounds = form.getBoundingClientRect();
  const boxes = {}, gaps = {}, issues = [];
  let previous;
  function add(name, rect) {
    const {left, top, right, bottom} = rect;
    boxes[name] = {left, top, right, bottom};
    if (rect.height <= 0 || rect.width <= 0 || Math.abs(left - bounds.left) > 1 || right > bounds.right + 1)
      issues.push([name, 'invisible or misaligned']);
    if (previous) {
      const gap = top - boxes[previous].bottom;
      gaps[previous + ':' + name] = gap;
      // Leave space for the 3px keyboard focus outline, even at fractional zoom.
      if (gap < 4) issues.push([previous, name, 'insufficient vertical separation', gap]);
    }
    previous = name;
  }
  for (const field of form.querySelectorAll('input[type=password]')) {
    const label = field.labels[0];
    const caption = document.createRange();
    caption.selectNodeContents(label);
    if (label.contains(field)) caption.setEndBefore(field);
    add(field.name + '-label', caption.getBoundingClientRect());
    add(field.name, field.getBoundingClientRect());
    if (field.getAttribute('aria-invalid') === 'true') {
      const error = document.getElementById(field.getAttribute('aria-describedby'));
      add('error', error.getBoundingClientRect());
      if (error.scrollWidth > error.clientWidth + 1 || error.scrollHeight > error.clientHeight + 1)
        issues.push(['error', 'clipped']);
    }
  }
  add('save', form.querySelector('button').getBoundingClientRect());
  add('logout', document.querySelector('form[action="/logout"] button').getBoundingClientRect());
  return {boxes, gaps, issues};
}
