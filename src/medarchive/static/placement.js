(() => {
    const form = document.querySelector('.placement-batch');
    if (!document.querySelector('.placement-view table')) return;
    const all = document.querySelector('#placement-all');
    const clear = form?.querySelector('[data-clear-boxes]');
    const query = document.querySelector('#placement-query');
    const source = document.querySelector('#placement-source');
    const shelf = form?.elements.shelf_id;
    const single = document.querySelector('#placement-single');
    const normalize = value => value.toLowerCase().replaceAll('ё', 'е');
    const rows = [...document.querySelectorAll('tr[data-item]')].map(row => ({
        row, choice: row.querySelector('input[type=checkbox]'),
        text: normalize([...row.querySelectorAll('[data-search]')].map(el => el.textContent).join(' '))
    }));

    function refresh() {
        if (!form) return;
        const choices = rows.filter(({row, choice}) => !row.hidden && choice);
        const checked = choices.filter(({choice}) => choice.checked);
        all.disabled = !choices.length;
        all.checked = !!checked.length && checked.length === choices.length;
        all.indeterminate = !!checked.length && !all.checked;
        clear.disabled = !checked.length;
        form.querySelector('[data-box-count]').textContent = 'Выбрано: ' + checked.length;
        if (shelf) {
            const occupied = new Set(checked.map(({row}) => row.dataset.shelf));
            for (const option of shelf.options) {
                option.disabled = !!option.value && occupied.has(option.value);
                if (option.disabled && option.selected) shelf.value = '';
            }
        }
        form.querySelector('[type=submit]').disabled = !checked.length || !!(shelf && !shelf.value);
    }

    function filter() {
        const words = normalize(query?.value || '').trim().split(/\s+/);
        const current = source?.value || '';
        let count = 0;
        for (const {row, choice, text} of rows) {
            row.hidden = !!(current && row.dataset.shelf !== current) || !words.every(word => text.includes(word));
            if (row.hidden && choice) choice.checked = false;
            if (!row.hidden) count++;
        }
        if (query) {
            document.querySelector('#placement-found').textContent = 'Найдено: ' + count;
            if (form) {
                form.elements.filter_text.value = query.value;
                form.elements.source.value = current;
            }
        }
        document.querySelector('#placement-empty').hidden = !!count;
        refresh();
    }
    function choose(checked) {
        for (const {row, choice} of rows) if (choice) choice.checked = checked && !row.hidden;
        refresh();
    }
    if (all) all.onchange = () => choose(all.checked);
    if (clear) clear.onclick = () => choose(false);
    query?.addEventListener('input', filter);
    source?.addEventListener('change', filter);
    document.addEventListener('change', event => { if (event.target.form === form) refresh(); });
    window.addEventListener('pageshow', event => {
        if (event.persisted) location.reload();
        else filter();
    });
    filter();

    // Native popovers escape the scrolling table and handle Escape and light dismissal.
    for (const button of document.querySelectorAll('.placement-view [popovertarget]')) {
        const menu = button.popoverTargetElement;
        menu.addEventListener('toggle', event => {
            if (event.newState !== 'open') return;
            const rect = button.getBoundingClientRect();
            menu.style.left = Math.max(8, rect.right - menu.offsetWidth) + 'px';
            menu.style.top = Math.max(8, Math.min(rect.bottom + 3, innerHeight - menu.offsetHeight - 8)) + 'px';
        });
    }
    if (single) {
        const assign = single.querySelector('form');
        function open(button, value = '') {
            const row = button.closest('tr');
            const menu = button.closest('[popover]');
            if (menu.matches(':popover-open')) menu.hidePopover();
            row.querySelector('[popovertarget]').focus({preventScroll: true});
            assign.elements.box_id.value = button.dataset.assign;
            single.querySelector('h2 span').textContent = row.querySelector('[data-search]').textContent;
            const target = assign.elements.shelf_id;
            for (const option of target.options) option.hidden = !!option.value && option.value === row.dataset.shelf;
            target.value = value === row.dataset.shelf ? '' : value;
            single.showModal();
        }
        for (const button of document.querySelectorAll('[data-assign]')) {
            button.onclick = () => open(button);
            if (button.dataset.assign === single.dataset.retry) open(button, single.dataset.shelf);
        }
        single.querySelector('[type=button]').onclick = () => single.close();
    }
})();
