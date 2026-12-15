// Register in <head>: a freshly navigated form must never outrun its confirmation.
(() => {
    let pending = null;
    let approved = null;
    let sending = null;

    // A missing script must leave consequential controls unavailable.
    document.addEventListener('DOMContentLoaded', () => {
        for (const form of document.querySelectorAll('form[data-confirm]')) {
            form.inert = false;
            form.querySelector('[aria-invalid=true][autofocus]')?.focus();
            for (const control of form.elements) {
                if (control.getAttribute('form') === form.id) control.inert = false;
            }
        }
    });

    function confirmAction(form, submitter) {
        const trigger = submitter || document.activeElement;
        const dialog = document.createElement('dialog');
        pending = dialog;
        dialog.className = 'co-modal ma-confirm';
        dialog.setAttribute('aria-labelledby', 'confirm-title');
        dialog.setAttribute('aria-describedby', 'confirm-details');
        dialog.innerHTML = `
            <h2 id="confirm-title"></h2>
            <div id="confirm-details"></div>
            <div class="co-actions">
                <button type="button" class="btn btn-secondary" autofocus>Отмена</button>
                <button type="button" class="btn btn-primary">Подтвердить</button>
            </div>`;
        dialog.querySelector('h2').textContent = form.dataset.title || 'Подтверждение';
        const details = dialog.querySelector('#confirm-details');
        const reason = form.elements.namedItem('reason')?.value.trim();
        const message = form.id === 'co-external-form'
            ? 'Оформить внешнее хранение для ' + form.querySelectorAll('[name=card_ids]').length + ' карт?'
            : form.dataset.confirm;
        const basis = form.dataset.basis || (reason && 'Основание — ' + reason);
        for (const line of [form.dataset.identity, basis, message]) {
            if (!line) continue;
            const p = document.createElement('p');
            p.textContent = line;
            details.append(p);
        }
        const [cancel, accept] = dialog.querySelectorAll('button');
        function close() {
            if (!dialog.open) return;
            dialog.close();
            dialog.remove();
            pending = null;
            if (trigger?.isConnected) trigger.focus();
        }
        cancel.onclick = close;
        dialog.oncancel = event => {
            event.preventDefault();
            close();
        };
        accept.onclick = () => {
            if (!dialog.open || !form.isConnected) return;
            close();
            if (reason !== form.elements.namedItem('reason')?.value.trim()) return;
            approved = form;
            try { form.requestSubmit(submitter || undefined); }
            finally { approved = null; }
        };
        document.body.append(dialog);
        dialog.showModal();
    }

    document.addEventListener('input', event => {
        const input = event.target;
        const invalid = input.form?.querySelector('[aria-describedby="field-error"]');
        if (invalid && invalid.name === input.name) {
            invalid.removeAttribute('aria-invalid');
            invalid.removeAttribute('aria-describedby');
            input.form.querySelector('#field-error')?.remove();
        }
    });

    function fieldError(field, message) {
        field.form.querySelector('#field-error')?.remove();
        const error = document.createElement('p');
        error.id = 'selection-error';
        error.className = 'flash flash-error';
        error.setAttribute('role', 'alert');
        error.textContent = message;
        (field.closest('fieldset') || field.closest('label') || field).after(error);
        field.setAttribute('aria-invalid', 'true');
        field.setAttribute('aria-describedby', error.id);
        field.focus();
        const form = field.form;
        function clear() {
            error.remove();
            field.removeAttribute('aria-invalid');
            field.removeAttribute('aria-describedby');
            form.removeEventListener('input', clear);
        }
        form.addEventListener('input', clear);
    }

    document.addEventListener('submit', event => {
        const form = event.target;
        if (event.defaultPrevented || form.method !== 'post' || form.hasAttribute('hx-post')) return;
        if (pending || sending) {
            event.preventDefault();
            return;
        }
        const group = form.dataset.selection;
        if (group && !form.querySelector('input[name="' + group + '"]:checked')) {
            event.preventDefault();
            const first = form.querySelector('input[name="' + group + '"]');
            if (!first && !form.querySelector('#selection-error')) {
                const message = document.createElement('p');
                message.id = 'selection-error';
                message.setAttribute('role', 'alert');
                message.className = 'flash flash-error';
                message.textContent = 'Нет доступных позиций для выбора.';
                form.prepend(message);
            } else if (first && !form.querySelector('#selection-error')) {
                fieldError(first, group === 'box_id' ? 'Выберите хотя бы одну коробку.' : 'Выберите хотя бы одну карту.');
            } else first?.focus();
            return;
        }
        if (form.dataset.confirm && approved !== form) {
            event.preventDefault();
            const reason = form.elements.namedItem('reason');
            if (reason?.required && !reason.value.trim()) {
                if (!form.querySelector('#selection-error')) fieldError(reason, 'Укажите основание.');
                else reason.focus();
                return;
            }
            confirmAction(form, event.submitter);
            return;
        }
        // Keep successful controls (including the submitter and command key) in FormData.
        sending = form;
        form.setAttribute('aria-busy', 'true');
        const status = document.createElement('span');
        status.className = 'ma-progress';
        status.setAttribute('role', 'status');
        status.textContent = 'Выполняется…';
        (event.submitter || form).after(status);
    });
    window.addEventListener('pageshow', () => {
        sending?.removeAttribute('aria-busy');
        sending = null;
        document.querySelectorAll('.ma-progress').forEach(node => node.remove());
    });
})();
