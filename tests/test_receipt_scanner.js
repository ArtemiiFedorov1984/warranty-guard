// Run with node --test tests/test_receipt_scanner.js. No browser or npm dependencies.
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const test = require("node:test");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "../static/js/main.js"), "utf8");

function control(extra = {}) {
    const listeners = {};
    return {
        value: "",
        addEventListener(name, listener) { listeners[name] = listener; },
        emit(name, event) { return listeners[name](event); },
        removeAttribute(name) { delete this[name]; },
        focus() {},
        ...extra,
    };
}

const MiB = 1024 * 1024;
const png = Buffer.from(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR4nGP4DwABAQEAsTj2FAAAAABJRU5ErkJggg==",
    "base64",
);

// Only the headers are real here. Browser image decoding and canvas are simulated.
function photo(width = 4032, height = 3024, size = 0) {
    const header = Buffer.from("ffd8ffe1000601020304ffc00011080000000003011100021100031100ffd9", "hex");
    header.writeUInt16BE(height, 15);
    header.writeUInt16BE(width, 17);
    return new File([header, Buffer.alloc(Math.max(0, size - header.length))], "photo.jpg", { type: "image/jpeg" });
}

async function scanner(options = {}) {
    const fields = { csrf_token: { value: "session-token" } };
    for (const name of ["name", "price", "model", "retailer", "brand", "category", "purchase_date", "warranty_months"]) {
        fields[name] = control({ name });
    }
    const form = control({ onformdata: null, elements: { namedItem: name => fields[name] } });
    const file = control({
        form, files: [], dataset: { maxBytes: 5242880 }, capture: "",
        setAttribute(name, value) { this[name] = value; },
        click() { this.captured = this.capture; },
    });
    Object.defineProperty(file, "value", { set(value) { if (!value) this.files = []; } });
    const scan = control({ dataset: { scanUrl: "/items/scan-receipt" }, textContent: "Scan & Auto-Fill" });
    const status = control();
    const remove = control();
    const attach = control({ checked: true });
    const preview = control();
    const camera = control();
    const elements = {
        receipt_image: file, "scan-receipt-btn": scan, "remove-receipt": remove,
        "scan-status": status, "receipt-preview": preview, "receipt-camera": camera,
        attach_receipt: attach,
    };
    const urls = new Map();
    let serial = 0;
    const URL = {
        createObjectURL(blob) {
            const url = "blob:" + ++serial;
            urls.set(url, blob);
            return url;
        },
        revokeObjectURL(url) { urls.delete(url); },
    };
    const decoded = [];
    class Image {
        async decode() {
            const input = urls.get(this.src);
            decoded.push(input);
            [this.naturalWidth, this.naturalHeight] = input.type === "image/jpeg"
                ? options.dimensions || [4032, 3024] : [1, 1];
            if (options.decode) await options.decode(input);
        }
        removeAttribute(name) { delete this[name]; }
    }
    const draws = [];
    const encodes = [];
    const canvas = {
        getContext: () => ({
            fillRect() {},
            drawImage(image, x, y, w, h) { draws.push([urls.get(image.src), w, h]); },
        }),
        toBlob(resolve, type, quality) {
            encodes.push([type, quality]);
            const result = photo(this.width, this.height);
            if (options.encode) options.encode(resolve, result, quality);
            else resolve(result);
        },
    };
    const document = control({
        getElementById: id => elements[id],
        createElement(tag) { assert.equal(tag, "canvas"); return canvas; },
    });
    const requests = [];
    function fetch(url, options) {
        assert.equal(url, scan.dataset.scanUrl);
        assert.equal(options.body.get("csrf_token"), "session-token");
        return new Promise((resolve, reject) => requests.push({
            signal: options.signal, reject, image: options.body.get("receipt_image"),
            respond: fields => resolve({ ok: true, json: async () => ({ fields }) }),
        }));
    }
    runInNewContext(source, { document, fetch, AbortController, URL, FormData, File, Image, setTimeout });
    document.emit("DOMContentLoaded");
    function select(input = new File([png], "receipt.png", { type: "image/png" })) {
        file.files = [input];
        return file.emit("change");
    }
    function edit(name, value, event = "input") {
        fields[name].value = value;
        form.emit(event, { target: fields[name] });
    }
    async function fill(values) {
        const pending = scan.emit("click");
        requests.at(-1).respond(values);
        await pending;
    }
    function submitAllowed() {
        let allowed = true;
        form.emit("submit", { preventDefault() { allowed = false; } });
        return allowed;
    }
    function multipart() {
        const formData = new FormData();
        formData.set("csrf_token", fields.csrf_token.value);
        if (file.files[0]) formData.append("receipt_image", file.files[0]);
        form.emit("formdata", { formData });
        return formData;
    }
    await select();
    return { fields, form, file, scan, status, remove, attach, requests, select, edit, fill,
        submitAllowed, multipart, preview, camera, urls, decoded, draws, encodes, canvas };
}

test("only untouched blanks are filled and reported, even during a scan", async () => {
    const { fields, form, status, scan, requests } = await scanner();
    fields.name.value = "My product";
    const pending = scan.emit("click");
    form.emit("input", { target: { name: "model" } }); // deliberately cleared
    requests[0].respond({ name: "Other", model: "X", price: "42.00", csrf_token: "bad" });
    await pending;
    assert.equal(fields.name.value, "My product");
    assert.equal(fields.model.value, "");
    assert.equal(fields.price.value, "42.00");
    assert.equal(fields.csrf_token.value, "session-token");
    assert.match(status.textContent, /^Filled Price\./);
    assert.equal(scan.disabled, false);
});

test("duplicate clicks and late responses cannot replace a newer scan", async () => {
    const { fields, scan, select, requests } = await scanner();
    const first = scan.emit("click");
    await scan.emit("click");
    assert.equal(requests.length, 1);
    await select();
    assert.equal(requests[0].signal.aborted, true);
    const second = scan.emit("click");
    requests[0].respond({ name: "Old" });
    await first;
    assert.equal(scan.disabled, true);
    requests[1].respond({ name: "New" });
    await second;
    assert.equal(fields.name.value, "New");
    assert.equal(scan.disabled, false);
});

test("removal discards pending results, failure allows retry, opt-out omits the file", async () => {
    const { fields, form, file, select, scan, remove, attach, requests } = await scanner();
    const first = scan.emit("click");
    file.files = []; // clearing a native file input also empties its FileList
    remove.emit("click");
    requests[0].respond({ name: "Removed" });
    await first;
    assert.equal(fields.name.value, "");
    assert.equal(scan.disabled, true);
    await select();
    const retry = scan.emit("click");
    requests[1].reject(new Error("offline"));
    await retry;
    assert.equal(scan.disabled, false);
    assert.equal(scan.textContent, "Scan & Auto-Fill");
    const formData = new FormData();
    formData.append("receipt_image", file.files[0]);
    attach.checked = false;
    form.emit("formdata", { formData });
    assert.equal(formData.has("receipt_image"), false);
});

test("replacement clears only untouched OCR values, including after a same-value correction", async () => {
    const s = await scanner();
    s.edit("retailer", "My shop");
    await s.fill({ name: "First", price: "45.00", model: "A", brand: "Keep", category: "Electronics" });
    s.edit("price", "46.00");
    s.edit("model", "");
    s.edit("brand", "Keep");
    s.edit("category", "Other", "change");
    const replacement = s.select(); // same filename, different File
    assert.equal(s.fields.name.value, "");
    assert.equal(s.scan.disabled, true);
    await replacement;
    await s.fill({ name: "Second", price: "2.00", model: "B", brand: "New", category: "Electronics", retailer: "New" });
    assert.equal(s.fields.name.value, "Second");
    assert.equal(s.fields.price.value, "46.00");
    assert.equal(s.fields.model.value, "");
    assert.equal(s.fields.brand.value, "Keep");
    assert.equal(s.fields.category.value, "Other");
    assert.equal(s.fields.retailer.value, "My shop");
    s.remove.emit("click");
    assert.equal(s.fields.name.value, "");
    assert.equal(s.fields.price.value, "46.00");
    assert.equal(s.urls.size, 0);
    assert.equal(s.preview.hidden, true);
    assert.equal(s.submitAllowed(), true);
});

test("a rescan refreshes valid OCR values and retains omissions, manual edits and failures", async () => {
    const s = await scanner();
    await s.fill({ name: "First", price: "22.00", model: "AB", warranty_months: 24, purchase_date: "2026-12-10" });
    assert.equal(s.fields.warranty_months.value, "24");
    assert.equal(s.fields.purchase_date.value, "2026-12-10");
    s.edit("model", "");
    s.fields.price.value = "90.00"; // autofill without an input event
    await s.fill({ name: "Improved", price: "30.00", model: "CD", warranty_months: "" });
    assert.equal(s.fields.name.value, "Improved");
    assert.equal(s.fields.price.value, "90.00");
    assert.equal(s.fields.model.value, "");
    assert.equal(s.fields.warranty_months.value, "24");
    s.fields.warranty_months.validity = { valid: false };
    await s.fill({ warranty_months: -1 });
    assert.equal(s.fields.warranty_months.value, "24");
    const pending = s.scan.emit("click");
    s.requests.at(-1).reject(new Error("offline"));
    await pending;
    assert.equal(s.fields.name.value, "Improved");
    assert.equal(s.submitAllowed(), true);
    s.remove.emit("click");
    assert.equal(s.fields.name.value, "");
    assert.equal(s.fields.price.value, "90.00");
});

test("small still images keep their original bytes for preview, scan and save", async () => {
    const s = await scanner();
    for (const input of [
        s.file.files[0], photo(),
        new File([Buffer.from("524946461600000057454250565038580a00000000000000000000000000", "hex")],
            "still.webp", { type: "image/webp" }),
        new File([Buffer.from("524946461600000057454250565038200a0000000000009d012a01000100", "hex")],
            "lossy.webp", { type: "image/webp" }),
        new File([Buffer.from("5249464612000000574542505650384c050000002f0000000000", "hex")],
            "lossless.webp", { type: "image/webp" }),
    ]) {
        await s.select(input);
        assert.equal(s.urls.get(s.preview.src), input);
        await s.fill({});
        assert.equal(s.requests.at(-1).image, input);
        assert.equal(s.submitAllowed(), true);
        assert.deepEqual(s.multipart().getAll("receipt_image"), [input]);
        assert.equal(s.encodes.length, 0);
        assert.equal(s.urls.size, 1);
    }
});

test("camera capture optimizes a rotated photo and replaces the native upload with the scanned JPEG", async () => {
    const s = await scanner({ dimensions: [3024, 4032] });
    s.camera.emit("click");
    assert.equal(s.file.captured, "environment");
    assert.equal(s.file.capture, undefined);
    const original = photo(4032, 3024, 6 * MiB);
    await s.select(original);
    assert.match(s.status.textContent, /optimized JPEG/);
    const [[source, w, h]] = s.draws;
    assert.equal(source, original);
    assert.ok(w * h <= 6000000 && h <= 4096 && Math.abs(w / h - 0.75) < 0.001);
    const copy = s.urls.get(s.preview.src);
    assert.notEqual(copy, original);
    assert.equal(copy.type, "image/jpeg");
    assert.equal(copy.name, "photo-optimized.jpg");
    assert.ok(copy.size <= 4 * MiB);
    await s.fill({ name: "Item" });
    assert.match(s.status.textContent, /optimized JPEG/);
    assert.equal(s.requests[0].image, copy);
    assert.equal(s.submitAllowed(), true);
    const data = s.multipart();
    assert.equal(data.get("csrf_token"), "session-token");
    assert.equal(data.getAll("receipt_image").length, 1);
    assert.equal(data.get("receipt_image"), copy);
    s.attach.checked = false;
    assert.equal(s.multipart().has("receipt_image"), false);
    assert.equal(s.canvas.width, 0);
    assert.equal(s.urls.size, 1);
});

test("picker optimizes excessive dimensions or multipart size even below the HTTP limit", async () => {
    const s = await scanner({ dimensions: [5000, 4000], encode(resolve, blob, quality) {
        resolve(quality > 0.9 ? new Blob([Buffer.alloc(4 * MiB + 1)], { type: "image/jpeg" }) : blob);
    } });
    await s.select(photo(5000, 4000));
    assert.equal(s.encodes.length, 2);
    assert.equal(s.scan.disabled, false);
    assert.equal(s.multipart().get("receipt_image").name, "photo-optimized.jpg");
    const nearLimit = await scanner();
    await nearLimit.select(photo(4032, 3024, 4 * MiB + 1));
    assert.equal(nearLimit.encodes.length, 1);
    assert.equal(nearLimit.submitAllowed(), true);
});

test("unsafe headers, animation, unsupported types and input limits fail before decode", async () => {
    const s = await scanner();
    const animated = Buffer.from(png);
    animated.write("acTL", 37);
    for (const input of [
        photo(6000, 5000), photo(10001, 10), photo(100, 100, 20 * MiB + 1),
        new File([png], "picture.heic", { type: "image/heic" }),
        new File([png], "picture.jpg", { type: "image/jpeg" }),
        new File([png], "picture.png", { type: "image/webp" }),
        new File([animated], "animated.png", { type: "image/png" }),
        new File([Buffer.from("524946461600000057454250565038580a00000002000000000000000000", "hex")],
            "animated.webp", { type: "image/webp" }),
        new File(["bad"], "broken.png", { type: "image/png" }),
    ]) {
        await s.select(input);
        assert.equal(s.decoded.length, 1); // only the initial valid PNG
        assert.equal(s.preview.hidden, true);
        assert.equal(s.scan.disabled, true);
        assert.equal(s.status.className, "form-error");
        assert.equal(s.submitAllowed(), false);
        assert.equal(s.multipart().has("receipt_image"), false);
    }
    s.attach.checked = false;
    assert.equal(s.submitAllowed(), true);
    await s.select();
    assert.equal(s.scan.disabled, false);
});

test("failed decoding and bad or oversized encoder outputs allow manual recovery", async () => {
    for (const options of [
        { decode(input) { if (input.type === "image/jpeg") throw new Error("bad image"); } },
        { encode(resolve) { resolve(null); } },
        { encode(resolve) { resolve(new Blob([png], { type: "image/png" })); } },
        { encode(resolve) { resolve(photo(1, 1)); } },
        { encode(resolve) { resolve(photo(10, 10, 4 * MiB + 1)); } },
    ]) {
        const s = await scanner(options);
        await s.select(photo(4032, 3024, 5 * MiB));
        assert.equal(s.scan.disabled, true);
        assert.ok(s.encodes.length <= 3);
        assert.equal(s.urls.size, 0);
        assert.equal(s.submitAllowed(), false);
        s.remove.emit("click");
        assert.equal(s.submitAllowed(), true);
        await s.select();
        assert.equal(s.scan.disabled, false);
    }
});

test("replacement or removal during compression cannot send or resurrect the old photo", async () => {
    for (const replace of [true, false]) {
        let started;
        const encoding = new Promise(resolve => { started = resolve; });
        const s = await scanner({ encode(resolve, blob) { started(() => resolve(blob)); } });
        const pending = s.select(photo(4032, 3024, 6 * MiB));
        const finish = await encoding;
        assert.equal(s.submitAllowed(), false);
        assert.equal(s.multipart().has("receipt_image"), false);
        await s.scan.emit("click");
        assert.equal(s.requests.length, 0);
        const newer = replace ? s.select() : s.remove.emit("click");
        finish();
        await Promise.all([pending, newer]);
        assert.equal(s.urls.size, replace ? 1 : 0);
        assert.equal(s.scan.disabled, !replace);
        assert.equal(s.preview.hidden, !replace);
        assert.equal(s.multipart().get("receipt_image"), replace ? s.file.files[0] : null);
        assert.equal(s.submitAllowed(), true);
    }
});

test("a missing formdata event or a stale FileList never silently submits an oversized original", async () => {
    const s = await scanner();
    await s.select(photo(4032, 3024, 6 * MiB));
    delete s.form.onformdata;
    assert.equal(s.submitAllowed(), false);
    assert.match(s.status.textContent, /cannot attach/);
    s.file.files = [photo()];
    assert.equal(s.submitAllowed(), false);
    assert.equal(s.multipart().has("receipt_image"), false);
    await s.scan.emit("click");
    assert.equal(s.requests.length, 0);
});
