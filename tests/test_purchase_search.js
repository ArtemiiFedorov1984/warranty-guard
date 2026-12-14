// Node-only simulations of the DOM, timer and network used by Dashboard suggestions.
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const test = require("node:test");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "../static/js/purchase_search.js"), "utf8");
const origin = "https://example.test";
const camera = { name: "Camera", purchased: "10 Jan 2026", url: "/items/12" };
const radio = { name: "Radio", purchased: "2 Feb 2026", url: "/items/34" };
const success = (...items) => ({ ok: true, json: async () => items });

function element(tag) {
    const listeners = {};
    return {
        tag, children: [], textContent: "",
        get childElementCount() { return this.children.length; },
        set innerHTML(value) { throw new Error("Unsafe HTML insertion"); },
        append(child) { this.children.push(child); },
        replaceChildren() { this.children = []; },
        addEventListener(name, handler) { listeners[name] = handler; },
        emit(name, properties = {}) {
            const event = { target: this, preventDefault() { this.prevented = true; }, ...properties };
            listeners[name](event);
            return event;
        },
    };
}

function dashboard() {
    const form = element("form");
    form.dataset = { suggestions: "/purchases/suggestions" };
    form.filters = { category: "", status: "", expires_from: "", expires_to: "", sort: "priority" };
    const input = element("input");
    input.form = form;
    const field = element("div");
    const list = element("div");
    const status = element("span");
    const document = element("document");
    document.baseURI = origin + "/";
    document.activeElement = input;
    document.getElementById = id => ({ "purchase-query": input, "purchase-suggestions": list })[id];
    document.createElement = tag => {
        const node = element(tag);
        node.focus = () => { document.activeElement = node; };
        return node;
    };
    field.contains = target => target === input || list.children.includes(target);
    field.querySelector = selector => selector === ".suggestion-status" ? status : null;
    input.closest = selector => selector === ".search-field" ? field : null;
    input.focus = () => { document.activeElement = input; };
    const timers = new Map();
    const requests = [];
    const window = element("window");
    runInNewContext(source, {
        window, document, location: { origin }, URL, URLSearchParams,
        FormData: class {
            constructor(form) { return Object.entries({ q: input.value, ...form.filters }); }
        },
        setTimeout(callback, delay) { timers.set(callback, delay); return callback; },
        clearTimeout(callback) { timers.delete(callback); },
        fetch(url) {
            return new Promise((resolve, reject) => {
                requests.push({ url: new URL(url, origin), resolve, reject });
            });
        },
    });
    return {
        document, window, form, input, list, status, timers, requests,
        type(value) { input.value = value; input.emit("input"); },
        key(key) { return field.emit("keydown", { key, target: document.activeElement }); },
        send() {
            assert.equal(timers.size, 1);
            const [callback] = timers.keys();
            timers.delete(callback);
            const completed = callback();
            return { ...requests.at(-1), completed };
        },
    };
}

test("debounce only the latest nontrivial query and include current filters", () => {
    const page = dashboard();
    page.type(" a ");
    assert.equal(page.timers.size, 0);
    page.form.filters = {
        category: "Home Appliances", status: "Expiring Soon",
        expires_from: "2027-01-01", expires_to: "2027-01-15", sort: "name_desc",
    };
    for (const value of ["Ca", "Cam", "Cam & Lens"]) page.type(value);
    assert.equal(page.requests.length, 0);
    assert.deepEqual([...page.timers.values()], [300]);
    const { url } = page.send();
    assert.equal(url.pathname, "/purchases/suggestions");
    assert.deepEqual(Object.fromEntries(url.searchParams), {
        q: "Cam & Lens", category: "Home Appliances", status: "Expiring Soon",
        expires_from: "2027-01-01", expires_to: "2027-01-15",
    });
});

test("wait for composed input to finish and count a single Unicode character once", () => {
    const page = dashboard();
    page.type("📷");
    assert.equal(page.timers.size, 0);
    page.input.value = "カメラ";
    page.input.emit("input", { isComposing: true });
    assert.equal(page.timers.size, 0);
    page.input.emit("compositionend");
    assert.equal(page.send().url.searchParams.get("q"), "カメラ");
});

test("late results and errors cannot overwrite a newer result", async () => {
    const page = dashboard();
    page.type("Ca");
    const old = page.send();
    page.type("Cam");
    const failed = page.send();
    page.type("Radio");
    const latest = page.send();
    latest.resolve(success(radio));
    await latest.completed;
    old.resolve(success(camera));
    failed.reject(new Error("offline"));
    await Promise.all([old.completed, failed.completed]);
    assert.equal(page.list.hidden, false);
    assert.deepEqual(page.list.children.map(link => link.textContent), ["Radio"]);
});

test("clearing the query removes links, cancels a timer and ignores an in-flight request", async () => {
    const page = dashboard();
    page.type("Cam");
    const pending = page.send();
    page.type("Camera");
    page.type("");
    assert.equal(page.timers.size, 0);
    pending.resolve(success(camera));
    await pending.completed;
    assert.equal(page.list.hidden, true);
    assert.equal(page.list.childElementCount, 0);
    page.type("Radio");
    const next = page.send();
    next.resolve(success(radio));
    await next.completed;
    assert.equal(page.list.childElementCount, 1);
    page.type("");
    assert.equal(page.list.childElementCount, 0);
});

test("render purchase data as text and navigate using native same-origin links", async () => {
    const page = dashboard();
    const name = '<img src=x onerror="bad()">';
    page.type("img");
    const request = page.send();
    request.resolve(success(
        { ...camera, name, purchased: "<script>" },
        { ...radio, url: "javascript:bad()" },
        { ...camera, url: "//external.test/items/12" },
    ));
    await request.completed;
    assert.equal(page.list.childElementCount, 1);
    const [link] = page.list.children;
    assert.equal(link.tag, "a");
    assert.equal(link.href, origin + "/items/12");
    assert.equal(link.textContent, name);
    assert.equal(link.children[0].textContent, "Purchased <script>");
    assert.equal(page.document.activeElement, page.input);
    assert.equal(page.input.value, "img");
});

test("arrows navigate only on demand, Escape returns focus and Enter keeps native behavior", async () => {
    const page = dashboard();
    page.type("sony");
    const request = page.send();
    request.resolve(success(camera, radio));
    await request.completed;
    assert.ok(!page.key("Enter").prevented);
    assert.ok(page.key("ArrowDown").prevented);
    assert.equal(page.document.activeElement.href, origin + "/items/12");
    assert.ok(!page.key("Enter").prevented);
    page.key("ArrowDown");
    assert.equal(page.document.activeElement.href, origin + "/items/34");
    page.key("ArrowUp");
    assert.equal(page.document.activeElement.href, origin + "/items/12");
    assert.ok(page.key("Escape").prevented);
    assert.equal(page.document.activeElement, page.input);
    assert.equal(page.list.hidden, true);
    assert.equal(page.input.value, "sony");
});

test("filter changes, outside interactions and leaving the page dismiss pending suggestions", async () => {
    for (const [target, event] of [
        ["form", "change"], ["form", "submit"], ["document", "click"],
        ["document", "focusin"], ["window", "pagehide"],
    ]) {
        const page = dashboard();
        page.type("Cam");
        const pending = page.send();
        page[target].emit(event);
        pending.resolve(success(camera));
        await pending.completed;
        assert.equal(page.list.hidden, true);
        assert.equal(page.list.childElementCount, 0);
    }
});

test("moving from input to a suggestion does not discard the link before a click", async () => {
    const page = dashboard();
    page.type("Cam");
    const request = page.send();
    request.resolve(success(camera));
    await request.completed;
    page.form.emit("change", { target: page.input });
    page.document.emit("focusin", { target: page.list.children[0] });
    assert.equal(page.list.hidden, false);
    page.document.emit("click");
    assert.equal(page.list.hidden, true);
});

test("network, server and non-JSON failures leave full search available", async () => {
    const page = dashboard();
    for (const fail of [
        request => request.reject(new Error("offline")),
        request => request.resolve({ ok: false }),
        request => request.resolve({ ok: true, json() { throw new Error("login page"); } }),
    ]) {
        page.type("Camera");
        const request = page.send();
        fail(request);
        await request.completed;
        assert.equal(page.list.hidden, true);
        assert.match(page.status.textContent, /Enter to search/);
        assert.equal(page.input.value, "Camera");
        assert.ok(!page.form.emit("submit").prevented);
    }
});
