// Return only to known lists. Restore inputs, never cached results or permissions.
(() => {
    const key = 'ma-list:' + document.body.dataset.context;
    try {
        for (const name of Object.keys(sessionStorage)) {
            if (name.startsWith('ma-list:') && !name.startsWith(key)) sessionStorage.removeItem(name);
        }
    } catch { /* Storage is optional. */ }
    const url = new URL(location.href);
    const path = url.pathname;
    const params = url.searchParams;
    const lists = {
        '/requests/grouped': ['mode', 'period_from', 'period_to', 'register', 'work'],
        '/requests/archive/grouped': ['register'],
        '/search': ['registry', 'page'],
        '/admin/sections': ['tab'], '/admin/users': [], '/admin/branches': [], '/admin/couriers': [],
        '/packing': [], '/central/packing': [], '/placement': ['tab'],
        '/receive': ['mode', 'created_from', 'created_to'],
        '/central/custody': ['mode'],
        '/central/receive': ['mode', 'period_from', 'period_to'],
        '/central/receive/grouped': ['mode', 'period_from', 'period_to'],
        '/analytics/storage': ['placement', 'view', 'section', 'shelf', 'sort', 'page', 'number'],
        '/storage': ['placement', 'view', 'section', 'shelf', 'sort', 'page', 'number'],
        '/storage/occupancy': ['placement', 'view', 'section', 'shelf', 'sort', 'page'],
        '/transfer': ['register', 'direction', 'status', 'created_from', 'created_to', 'page'],
        '/shipments': ['register', 'direction', 'status', 'created_from', 'created_to', 'page']
    };
    const field = id => document.getElementById(id);
    function save(name, value) {
        try {
            sessionStorage.setItem(key + name, JSON.stringify({...value, time: Date.now()}));
        } catch { /* Navigation still works with storage disabled. */ }
    }
    function read(name) {
        try {
            const state = JSON.parse(sessionStorage.getItem(key + name));
            if (state && Date.now() - state.time < 1800000) return state;
            sessionStorage.removeItem(key + name);
        } catch { return null; }
    }
    document.querySelector('form[action="/logout"]')?.addEventListener('submit', () => {
        for (const name of ['list', 'restore', 'storage-input']) sessionStorage.removeItem(key + name);
    });
    const main = document.querySelector('main');
    if (!main) return;

    const objectQuery = field('admin-object-query');
    const objects = field('admin-object-results');
    let objectPage = Number(params.get('page')) || 1;
    let timer, controller;
    async function lookup(page, focus) {
        objectPage = page;
        controller?.abort();
        const active = controller = new AbortController();
        const filter = new URLSearchParams({registry: objectQuery.form.elements.registry.value, page});
        objects.textContent = 'Идёт поиск…';
        try {
            const response = await fetch('/search/results?' + filter, {
                method: 'POST', body: new FormData(objectQuery.form), cache: 'no-store', signal: active.signal
            });
            if (!response.ok) throw Error();
            const html = await response.text();
            if (active !== controller) return;
            objects.innerHTML = html;
            focus?.();
        } catch {
            if (active === controller) objects.textContent = 'Не удалось выполнить поиск. Повторите ввод.';
        }
    }
    objectQuery?.addEventListener('input', () => {
        clearTimeout(timer);
        controller?.abort();
        controller = null;
        objects.textContent = 'Идёт поиск…';
        timer = setTimeout(() => lookup(1), 300);
    });
    objectQuery?.form.addEventListener('submit', e => {
        e.preventDefault();
        clearTimeout(timer);
        lookup(1);
    });
    objects?.addEventListener('click', e => {
        const a = e.target.closest('a');
        if (!a) return;
        const page = new URL(a.href).searchParams.get('page');
        if (page) {
            e.preventDefault();
            lookup(Number(page), () => objects.querySelector('a')?.focus());
        }
    });

    const list = read('list');
    const directory = ['user', 'unit', 'courier', 'storage'].find(kind => field('admin-' + kind + '-query'));
    const dirQuery = field('admin-' + directory + '-query');
    const dirStatus = field('admin-' + directory + '-status');
    function record(link) {
        const keys = ['selected_request', 'selected', 'box_id', 'selected_shipment', 'selected_card', 'unit', 'create'];
        const id = keys.map(k => link.searchParams.get(k)).find(Boolean);
        if (id || /^\/cards\/[^/]+\/correct$/.test(link.pathname) || /^\/(admin\/users|shipments)\/[^/]+$/.test(link.pathname)) {
            return link.pathname + ':' + (id || '');
        }
    }
    const matches = target => [...main.querySelectorAll('a[href]')].filter(a =>
        a.offsetWidth && record(new URL(a.href)) === target);
    const detail = record(url);
    if (detail && list && list.detail === detail && Object.hasOwn(lists, list.path)) {
        const back = main.querySelector('[data-list-back]');
        if (back) {
            const dest = new URL(list.path, location.origin);
            for (const name of lists[list.path]) {
                if (typeof list.filters[name] === 'string') dest.searchParams.set(name, list.filters[name]);
            }
            if (list.path === '/transfer') dest.hash = 'sent-register';
            if (list.path === '/shipments' && path === '/requests/archive/grouped') {
                back.textContent = '← К отправлениям';
            }
            if (list.path === '/placement') {
                const writeOff = main.querySelector('form[action="/placement/write-off-box"]');
                if (writeOff) writeOff.action += list.filters.tab === 'move' ? '?tab=move' : '?tab=place';
                back.textContent = list.filters.tab === 'move' ? '← К перемещению' : '← К размещению';
            }
            if (list.path === '/storage/occupancy') back.textContent = '← К загрузке архива';
            back.href = dest;
            back.addEventListener('click', () => save('restore', list));
        }
    }
    if (path === '/storage' && params.has('box_id')) {
        // A rejected command returns a freshly authorized detail. Restore only choices still present.
        const saved = read('storage-input');
        save('storage-input', {});
        for (const form of main.querySelectorAll('form[action^="/placement/"]')) {
            if (params.has('error') && saved?.detail === detail && saved.action === form.action) {
                for (const option of form.querySelectorAll('option')) {
                    if (saved.values.includes(option.value)) option.selected = true;
                }
                for (const box of form.querySelectorAll('[type=checkbox]')) {
                    box.checked = saved.values.includes(box.value);
                }
            }
            form.addEventListener('submit', event => {
                if (event.defaultPrevented) return;
                const controls = form.querySelectorAll('select, input[type=checkbox]:checked');
                save('storage-input', {detail, action: form.action, values: [...controls].map(el => el.value)});
            });
        }
    }
    main.addEventListener('click', e => {
        const a = e.target.closest('a[href]');
        if (!a || a.hasAttribute('data-list-back') || !Object.hasOwn(lists, path)) return;
        const next = new URL(a.href);
        const target = record(next);
        if (!target || (detail && path !== '/analytics/storage') || next.origin !== location.origin) return;
        const filters = {};
        const current = new URL(location.href).searchParams;
        for (const name of lists[path]) if (current.has(name)) filters[name] = current.get(name);
        if (objectQuery) {
            filters.page = String(objectPage);
            filters.registry = objectQuery.form.elements.registry.value;
        }
        const report = field('archive-report-search');
        if (report) {
            for (const name of lists[path]) {
                if (report.form.elements[name]) filters[name] = report.form.elements[name].value;
            }
        }
        if (report) filters.page = field('archive-report-results').dataset.page;
        if (path === '/placement') {
            filters.tab = main.querySelector('.placement-view')?.dataset.tab || 'place';
            filters.source = field('placement-source')?.value;
        }
        const state = {path, filters, detail: target, index: matches(target).indexOf(a),
            query: (field('placement-query') || objectQuery || dirQuery || report || field('search-q') || field('co-registry-query'))?.value,
            status: dirStatus?.value};
        save('list', state);
        history.replaceState({...history.state, maList: target}, '');
    });
    window.addEventListener('pageshow', () => {
        const prior = history.state?.maList;
        const saved = read('list');
        const restore = prior && prior === saved?.detail ? saved : read('restore');
        if (detail || restore?.path !== path) return;
        save('list', {});
        save('restore', {});
        history.replaceState({...history.state, maList: null}, '');
        const focus = () => {
            const box = [...main.querySelectorAll('.report-box a')].find(a =>
                record(new URL(a.href)) === restore.detail);
            for (const selector of ['.report-section', '.report-shelf']) {
                box?.closest(selector)?.querySelector(':scope > .archive-v14-item button[aria-expanded="false"]')?.click();
            }
            const links = matches(restore.detail);
            const link = links[restore.index] || links[0];
            (link || main.querySelector('input:not([type=hidden]),select,a'))?.focus();
        };
        if (field('placement-query')) {
            if (field('placement-source')) field('placement-source').value = restore.filters.source || '';
            field('placement-query').value = restore.query || '';
            field('placement-query').dispatchEvent(new Event('input'));
            focus();
        } else if (objectQuery) {
            objectQuery.value = restore.query || '';
            lookup(Number(restore.filters.page), focus);
        } else if (field('co-registry-query') && restore.query) {
            const query = field('co-registry-query');
            if (field('co-registry-search').hidden) field('co-registry-search-toggle').click();
            query.value = restore.query;
            query.dispatchEvent(new Event('input'));
            focus();
        } else if (dirQuery) {
            dirQuery.value = restore.query || '';
            dirStatus.value = restore.status || 'all';
            dirStatus.dispatchEvent(new Event('change'));
            focus();
        } else if ((field('archive-report-search') || field('search-q')) && restore.query) {
            const report = field('archive-report-search') || field('search-q');
            report.addEventListener('htmx:afterRequest', focus, {once:true});
            if (report.form.elements.page) report.form.elements.page.value = restore.filters.page;
            report.value = restore.query;
            report.dispatchEvent(new Event('input', {bubbles:true}));
        } else focus();
    });
})();

const dispatch = document.getElementById('co-dispatch');
if (dispatch) {
    const updateCount = () => {
        const count = dispatch.querySelectorAll('[name="box_id"]:checked').length;
        dispatch.querySelector('[data-count]').textContent = 'Выбрано коробок: ' + count;
    };
    dispatch.addEventListener('change', updateCount);
    window.addEventListener('pageshow', updateCount);
    updateCount();
}

// Do not parse a date-only value as an instant in the browser's time zone.
if (CSS.supports('selector(input::-webkit-datetime-edit)')) {
    for (const input of document.querySelectorAll('main input[type=date]')) {
        const wrapper = document.createElement('span');
        wrapper.className = 'civil-field';
        const text = document.createElement('span');
        text.setAttribute('aria-hidden', 'true');
        input.before(wrapper);
        wrapper.append(input, text);
        const render = () => {
            text.textContent = input.value ? input.value.split('-').reverse().join('.') : 'дд.мм.гггг';
        };
        render();
        input.addEventListener('input', render);
        input.addEventListener('change', render);
        input.form?.addEventListener('reset', () => requestAnimationFrame(render));
        window.addEventListener('pageshow', render);
    }
}
