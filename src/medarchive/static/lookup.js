// Every input invalidates both the visible actions and any in-flight response,
// even if the user types the original value again before the debounce expires.
for (const source of document.querySelectorAll('[data-lookup]')) {
    const scan = source.dataset.lookup === 'scan';
    const field = source.matches('input') ? source : source.querySelector('input:not([type=hidden])');
    const results = () => document.querySelector(source.getAttribute('hx-target'));
    const clear = document.getElementById('search-clear');
    let current, timer;

    function busy() {
        const target = results();
        target.setAttribute('aria-busy', 'true');
        target.textContent = scan ? 'Распознаём карту…' : 'Идёт поиск…';
    }
    function search() {
        clearTimeout(timer);
        htmx.trigger(source, 'lookup');
    }
    function reset() {
        field.value = '';
        if (clear) clear.hidden = true;
        search();
        field.focus();
    }
    field.addEventListener('input', () => {
        current = null;
        if (scan) {
            results().replaceChildren();
            results().setAttribute('aria-busy', 'false');
            field.removeAttribute('aria-invalid');
            return;
        }
        if (clear) clear.hidden = !field.value;
        busy();
        clearTimeout(timer);
        timer = setTimeout(search, Number(source.dataset.lookup));
    });
    if (!scan) {
        source.addEventListener('lookup:cancel', () => {
            current = null;
            clearTimeout(timer);
            htmx.trigger(source, 'htmx:abort');
        });
        field.form.addEventListener('submit', event => {
            event.preventDefault();
            search();
        });
        clear?.addEventListener('click', reset);
        field.addEventListener('keydown', event => {
            if (event.key === 'Escape' && clear) {
                event.preventDefault();
                reset();
            }
        });
    }
    source.addEventListener('htmx:beforeRequest', event => {
        current = event.detail.xhr;
        busy();
    });
    document.addEventListener('htmx:beforeSwap', event => {
        const {target, xhr} = event.detail;
        if (target === results() && xhr !== current) event.preventDefault();
    });
    source.addEventListener('htmx:afterRequest', event => {
        const {xhr, successful} = event.detail;
        if (xhr !== current) return;
        const target = results();
        target.setAttribute('aria-busy', 'false');
        if (!successful) {
            const error = document.createElement('p');
            error.setAttribute('role', 'alert');
            error.className = 'flash flash-error';
            if (xhr.status === 401 || xhr.status === 403) {
                const link = document.createElement('a');
                link.href = '/login';
                link.textContent = 'Войти';
                error.append('Нет доступа. Проверьте сеанс и права. ', link);
                target.replaceChildren(error);
            } else {
                error.textContent = 'Не удалось загрузить результаты. Проверьте соединение.';
                const retry = document.createElement('button');
                retry.type = 'button';
                retry.className = 'btn btn-secondary';
                retry.textContent = 'Повторить';
                retry.onclick = () => {
                    field.focus();
                    if (scan) field.form.requestSubmit();
                    else search();
                };
                target.replaceChildren(error, retry);
            }
            if (scan) { field.focus(); field.select(); }
        } else if (field.id === 'archive-report-search') {
            history.replaceState(null, '', xhr.responseURL);
        } else if (scan) {
            const choices = target.querySelectorAll('form');
            field.value = '';
            if (!choices.length) field.setAttribute('aria-invalid', 'true');
            field.focus();
            if (choices.length === 1 && source.classList.contains('co-scan-panel')) {
                choices[0].requestSubmit();
            }
        }
    });
    if (scan && (source.matches('.co-scan-panel, .branch-scan') || location.hash === '#' + field.id)) {
        field.focus();
    }
}
