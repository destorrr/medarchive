(() => {
    const field = document.querySelector('input[name="service_year"]');
    if (!field) return;
    const mode = field.form.elements.packing_mode;
    const hint = document.getElementById("year-hint");
    function validate() {
        const mixed = mode?.value === "mixed";
        field.disabled = mixed;
        field.parentElement.hidden = mixed;
        const valid = /^[0-9]{4}$/.test(field.value) &&
            Number(field.value) >= 1900 && Number(field.value) <= Number(field.dataset.year);
        field.setCustomValidity(mixed || valid ? "" : hint.textContent);
    }
    field.addEventListener("input", validate);
    mode?.addEventListener("change", validate);
    validate();

    // Browsers cap long timers. Recheck with the server on wake or year rollover.
    let timer;
    function schedule(ms) {
        clearTimeout(timer);
        timer = setTimeout(refresh, Math.min(ms, 2_000_000_000));
    }
    async function refresh() {
        try {
            const response = await fetch("/packing", {
                cache: "no-store", headers: {"X-Packing-Calendar": "1"}
            });
            if (!response.ok) throw new Error();
            const {year, remaining_ms} = await response.json();
            field.dataset.year = year;
            hint.querySelector("span").textContent = year;
            validate();
            schedule(remaining_ms);
        } catch {
            schedule(60_000);
        }
    }
    schedule(Number(field.dataset.remaining));
    document.addEventListener("visibilitychange", () => {
        if (!document.hidden) refresh();
    });
    window.addEventListener("pageshow", event => {
        validate();
        if (event.persisted) refresh();
    });
})();
