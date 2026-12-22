// Keep the search in the current document, not in a redirect or browser storage.
// The existing protected POST/303/GET contract remains authoritative.
(() => {
    const workspace = document.getElementById('grouped-request-workspace');
    const field = document.getElementById('query');
    const feedback = document.getElementById('draft-feedback');
    if (!workspace || !field || !feedback || !window.fetch || typeof htmx === 'undefined') return;
    let busy = false, uncertain = false;

    function feedbackMessage(text, tone) {
        const message = document.createElement('div');
        message.className = 'ma-feedback flash flash-' + tone;
        message.setAttribute('role', tone === 'error' ? 'alert' : 'status');
        message.textContent = text;
        feedback.replaceChildren(message);
        return message;
    }

    workspace.addEventListener('submit', async event => {
        const form = event.target;
        if (busy || uncertain) {
            event.preventDefault();
            return;
        }
        if (!form.matches('form[data-draft-edit]')) return;
        event.preventDefault();
        event.stopPropagation();
        const body = new FormData(form);
        const requestId = body.get('request_id');
        const check = new URL('/requests/grouped', location.origin);
        check.searchParams.set('selected_request', requestId);
        for (const [name, value] of body) {
            if (['list_period_from', 'list_period_to', 'list_mode', 'list_work', 'list_register'].includes(name)) {
                check.searchParams.set(name.slice(5), value);
            }
        }
        const controls = [...workspace.querySelectorAll('form button')].map(button => [button, button.disabled]);
        busy = true;
        workspace.setAttribute('aria-busy', 'true');
        field.dispatchEvent(new Event('lookup:cancel'));
        field.readOnly = true;
        for (const [button] of controls) button.disabled = true;
        feedbackMessage('Выполняется…', 'neutral');
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 15000);
        try {
            const response = await fetch(form.action, {
                method: 'POST', body, credentials: 'same-origin', cache: 'no-store',
                signal: controller.signal,
            });
            if (!response.redirected && response.status === 409 &&
                response.headers.get('X-Medarchive-Conflict') === 'retry') {
                feedbackMessage('Конфликт одновременных изменений. Повторите операцию.', 'error');
                for (const [button, disabled] of controls) if (button.isConnected) button.disabled = disabled;
                field.readOnly = false;
                field.focus({preventScroll: true});
                return;
            }
            const destination = new URL(response.url);
            if (!response.ok || destination.origin !== location.origin ||
                destination.pathname !== '/requests/grouped' ||
                destination.searchParams.get('selected_request') !== requestId) {
                throw new Error('Unconfirmed result');
            }
            const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
            const ids = ['co-matches', 'draft-summary', 'draft-composition', 'draft-actions'];
            const replacements = ids.map(id => [document.getElementById(id), doc.getElementById(id)]);
            if (replacements.some(([oldNode, newNode]) => !oldNode || !newNode)) {
                throw new Error('Draft unavailable');
            }
            const result = doc.querySelector('#main-content > .flash-error, #main-content > .flash-success');
            if (!result) throw new Error('Unconfirmed result');
            for (const [oldNode, newNode] of replacements) {
                oldNode.replaceWith(document.importNode(newNode, true));
            }
            workspace.dispatchEvent(new Event('ma:forms-updated', {bubbles: true}));
            document.querySelectorAll('#main-content > .flash-error, #main-content > .flash-success').forEach(node => node.remove());
            feedbackMessage(result.textContent.trim(), result.classList.contains('flash-error') ? 'error' : 'success');
            for (const [button, disabled] of controls) if (button.isConnected) button.disabled = disabled;
            field.readOnly = false;
            if (!document.getElementById('co-search-pane').hidden) {
                field.focus({preventScroll: true});
                htmx.trigger(field, 'lookup');
            }
        } catch {
            // A failed connection may follow a committed command. Never repeat it
            // automatically or leave obsolete edit controls actionable.
            uncertain = true;
            field.readOnly = true;
            workspace.querySelectorAll('form button').forEach(button => button.disabled = true);
            document.getElementById('co-matches')?.replaceChildren();
            const message = feedbackMessage('Результат операции неизвестен или черновик недоступен. Проверьте состояние перед следующими действиями. ', 'error');
            const link = document.createElement('a');
            link.href = check.pathname + check.search;
            link.textContent = 'Проверить состояние';
            link.className = 'btn btn-secondary btn-sm';
            message.append(link);
            message.tabIndex = -1;
            message.focus();
        } finally {
            clearTimeout(timer);
            busy = false;
            workspace.removeAttribute('aria-busy');
        }
    }, true);
})();
