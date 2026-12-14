// The GET form works independently of these optional shortcuts to Item Details.
(() => {
    const input = document.getElementById("purchase-query");
    const list = document.getElementById("purchase-suggestions");
    if (!input || !list || typeof fetch !== "function") return;

    const form = input.form;
    const field = input.closest(".search-field");
    const status = field.querySelector(".suggestion-status");
    let timer;
    let revision = 0;

    function dismiss() {
        clearTimeout(timer);
        revision++;
        list.hidden = true;
        list.replaceChildren();
        status.textContent = "";
    }

    async function suggest(current) {
        try {
            const params = new URLSearchParams(new FormData(form));
            params.delete("sort");
            const response = await fetch(form.dataset.suggestions + "?" + params);
            if (!response.ok) throw new Error("Suggestions unavailable");
            const items = await response.json();
            if (current !== revision) return;

            for (const item of items) {
                const url = new URL(item.url, document.baseURI);
                if (url.origin !== location.origin) continue;
                const link = document.createElement("a");
                link.href = url.href;
                link.textContent = item.name;
                const date = document.createElement("span");
                date.className = "field-help";
                date.textContent = "Purchased " + item.purchased;
                link.append(date);
                list.append(link);
            }
            list.hidden = !list.childElementCount;
            status.textContent = list.hidden ? "No suggestions." :
                "Suggestions available. Press Down to explore or Enter to search.";
        } catch {
            if (current === revision) {
                dismiss();
                status.textContent = "Suggestions unavailable. Press Enter to search.";
            }
        }
    }

    function schedule(event) {
        dismiss();
        if (event.isComposing || [...input.value.trim()].length < 2) return;
        const current = revision;
        timer = setTimeout(() => suggest(current), 300);
    }
    input.addEventListener("input", schedule);
    input.addEventListener("compositionend", schedule);

    // Native links support Tab, Enter, mouse and touch. Keep focus in the
    // input until the user explicitly moves to a suggestion.
    field.addEventListener("keydown", event => {
        if (event.isComposing) return;
        if (event.key === "Escape") {
            event.preventDefault();
            dismiss();
            input.focus();
        } else if (!list.hidden && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
            event.preventDefault();
            const stops = [input, ...list.children];
            const step = event.key === "ArrowDown" ? 1 : -1;
            const index = stops.indexOf(event.target);
            stops[(index + step + stops.length) % stops.length].focus();
        }
    });

    form.addEventListener("change", event => {
        if (event.target !== input) dismiss();
    });
    form.addEventListener("submit", dismiss);
    function dismissOutside(event) {
        if (!field.contains(event.target)) dismiss();
    }
    document.addEventListener("focusin", dismissOutside);
    document.addEventListener("click", dismissOutside);
    window.addEventListener("pagehide", dismiss);
})();
