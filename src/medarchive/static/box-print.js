(() => {
    const main = document.querySelector('main');
    const button = document.querySelector('#print');
    const notice = document.querySelector('#notice');
    const fit = document.querySelector('#fit');
    const plus = document.querySelector('#plus');
    const minus = document.querySelector('#minus');
    const mm = 96 / 25.4;
    let source = document.querySelector('#source');
    let ratio = 1;
    let fitting = true;
    let busy = false;

    function zoom(value) {
        fitting = value === undefined;
        ratio = fitting ? Math.min((main.clientWidth - 26) / (210 * mm),
            (main.clientHeight - 50) / (297 * mm)) : Math.min(3, Math.max(.15, value));
        ratio = Math.max(.05, ratio);
        fit.setAttribute('aria-pressed', String(fitting));
        plus.disabled = ratio >= 3;
        minus.disabled = ratio <= .15;
        document.querySelector('#scale').value = Math.round(ratio * 100) + '%';
        main.style.setProperty('--width', 210 * mm * ratio + 'px');
        main.style.setProperty('--height', 297 * mm * ratio + 'px');
        main.style.setProperty('--ratio', ratio);
        // Keep the centred label in view when the enlarged sheet exceeds the viewport.
        if (!fitting && main.querySelector('.mark')) {
            main.scrollLeft = (main.scrollWidth - main.clientWidth) / 2;
            main.scrollTop = (main.scrollHeight - main.clientHeight) / 2;
        }
    }

    // Lay out at paper width once. Screen zoom only transforms the resulting sheets.
    function paginate() {
        main.replaceChildren();
        main.style.removeProperty('--ratio');
        const original = source.content.querySelector('section');
        const sheet = () => {
            const page = document.createElement('article');
            page.innerHTML = '<div class="folio"></div><div class="frame"></div>';
            main.append(page);
            const section = original.cloneNode(false);
            page.lastElementChild.append(section);
            return section;
        };
        let section = sheet();
        section.append(original.querySelector('.heading').cloneNode(true));
        const table = original.querySelector('table');
        if (table) {
            // Measure all rows in a single layout pass at the same fixed column widths.
            const measured = table.cloneNode(true);
            const total = original.querySelector('strong').cloneNode(true);
            section.append(measured, total);
            const rows = Array.from(measured.tBodies[0].rows);
            const height = node => node.getBoundingClientRect().height;
            const heights = rows.map(height);
            const available = 264 * mm - height(measured.tHead) - height(total);
            const heading = measured.getBoundingClientRect().top - section.getBoundingClientRect().top;
            let remaining = available - heading;
            measured.remove();
            function grid() {
                const grid = table.cloneNode(false);
                grid.append(table.tHead.cloneNode(true));
                section.append(grid, total);
                return grid.createTBody();
            }
            let body = grid();
            for (const [index, row] of rows.entries()) {
                const lastPair = index === rows.length - 2 && body.rows.length > 0;
                const pairHeight = lastPair ? heights[index] + heights[index + 1] : 0;
                const keepTogether = lastPair && pairHeight <= available && pairHeight > remaining;
                if (heights[index] > remaining || keepTogether) {
                    if (!body.rows.length || heights[index] > available) throw new Error('row');
                    section = sheet();
                    body = grid();
                    remaining = available;
                }
                body.append(row);
                remaining -= heights[index];
            }
        }
        for (const [index, page] of Array.from(main.children).entries()) {
            const content = page.querySelector('section');
            if (content.scrollHeight > 265 * mm + 1 || content.scrollWidth > 180 * mm + 1) {
                throw new Error('overflow');
            }
            page.firstElementChild.textContent = 'Лист ' + (index + 1) + ' из ' + main.children.length;
        }
        zoom();
        main.scrollTo(0, 0);
    }

    function render() {
        try {
            paginate();
            button.disabled = false;
        } catch {
            main.replaceChildren();
            button.disabled = true;
            notice.textContent = 'Документ не помещается на листах A4. Печать недоступна.';
        }
    }

    function unlock() {
        document.body.classList.remove('verified');
        busy = false;
        button.disabled = !main.children.length;
    }

    async function check() {
        if (busy || button.disabled) return;
        busy = button.disabled = true;
        notice.textContent = 'Проверяем актуальность документа…';
        try {
            const response = await fetch(location.pathname, {
                cache: 'no-store', mode: 'same-origin', redirect: 'manual', signal: AbortSignal.timeout(15000)
            });
            if ([401, 403, 404].includes(response.status) || response.type === 'opaqueredirect') {
                main.replaceChildren();
                source.remove();
                notice.textContent = 'Документ недоступен. Проверьте вход и права доступа.';
                return;
            }
            if (!response.ok) throw new Error('response');
            const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
            const next = doc.querySelector('template#source');
            if (!next?.dataset.revision) throw new Error('document');
            if (next.outerHTML !== source.outerHTML) {
                source.replaceWith(next);
                source = next;
                notice.textContent = 'Данные изменились. Проверьте новый документ и нажмите «Печать» ещё раз.';
                render();
                return;
            }
            // Print the already reviewed DOM synchronously. No second navigation or data read.
            notice.textContent = '';
            document.body.classList.add('verified');
            window.print();
        } catch {
            document.body.classList.remove('verified');
            notice.textContent = 'Не удалось проверить документ. Проверьте соединение и повторите печать.';
        } finally {
            if (!document.body.classList.contains('verified')) unlock();
        }
    }

    window.addEventListener('afterprint', () => {
        if (document.body.classList.contains('verified')) unlock();
    });
    window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
    document.addEventListener('keydown', event => {
        if ((event.ctrlKey || event.metaKey) && event.code === 'KeyP') {
            event.preventDefault();
            if (!event.repeat) check();
        }
    });
    button.onclick = check;
    fit.onclick = () => zoom();
    minus.onclick = () => zoom(ratio - .15);
    plus.onclick = () => zoom(ratio + .15);
    new ResizeObserver(() => { if (fitting) zoom(); }).observe(main);
    render();
})();
