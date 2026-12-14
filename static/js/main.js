const backToTop = document.getElementById("back-to-top");

if (backToTop) {
    const updateVisibility = () => {
        const hidden = window.scrollY < 400;
        if (backToTop.hidden !== hidden) {
            backToTop.hidden = hidden;
        }
    };

    backToTop.addEventListener("click", () => {
        // Keep keyboard navigation at the top when the button disappears.
        document.querySelector(".brand")?.focus({ preventScroll: true });
        const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        window.scrollTo({ top: 0, behavior: reducedMotion ? "instant" : "smooth" });
    });

    window.addEventListener("scroll", updateVisibility, { passive: true });
    window.addEventListener("pageshow", updateVisibility);
    updateVisibility();
}

document.addEventListener("DOMContentLoaded", () => {
    const fileInput = document.getElementById("receipt_image");
    const scanButton = document.getElementById("scan-receipt-btn");
    const statusBox = document.getElementById("scan-status");
    const previewImg = document.getElementById("receipt-preview");

    const form = fileInput?.form;
    const attach = document.getElementById("attach_receipt");
    const removeButton = document.getElementById("remove-receipt");
    const cameraButton = document.getElementById("receipt-camera");
    if (!form || !scanButton || !statusBox || !previewImg || !attach || !removeButton || !cameraButton) {
        return;
    }

    const FIELD_LABELS = {
        name: "Product Name",
        category: "Category",
        brand: "Brand",
        model: "Model",
        purchase_date: "Purchase Date",
        warranty_months: "Warranty Duration",
        retailer: "Retailer",
        price: "Price",
    };

    const retry = form.elements.namedItem("receipt_retry");
    const scanLabel = scanButton.textContent;

    // Bound metadata reads and decoded memory before creating a browser image.
    const MiB = 1024 * 1024;
    const fileBudget = Number(fileInput.dataset.maxBytes) - MiB;
    const formatError = "Choose a readable, still PNG, JPEG or WebP photo.";
    const sizeError = "Choose a photo up to 20 MiB, 25 megapixels and 10,000 pixels per side.";
    const copyError = "Could not prepare this photo. Try a smaller image.";
    const imageTypes = { png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", webp: "image/webp" };

    function imageDimensions(data, type) {
        // Look only at encoded dimensions. Pillow still validates the entire file.
        const tag = i => String.fromCharCode(...new Uint8Array(data.buffer, i, 4));
        if (type === "image/png" && data.getUint32(0) === 0x89504e47 &&
                data.getUint32(4) === 0x0d0a1a0a && tag(12) === "IHDR") {
            for (let i = 33; i + 8 <= data.byteLength; i += 12 + data.getUint32(i)) {
                if (tag(i + 4) === "acTL") break; // Never flatten an animated receipt.
                if (tag(i + 4) === "IDAT") return [data.getUint32(16), data.getUint32(20)];
            }
        }
        if (type === "image/jpeg" && data.getUint16(0) === 0xffd8) {
            // Skip EXIF, thumbnails and other segments until a start-of-frame marker.
            let i = 2;
            while (i + 4 <= data.byteLength && data.getUint8(i++) === 0xff) {
                while (data.getUint8(i) === 0xff) i++;
                const marker = data.getUint8(i++);
                const length = data.getUint16(i);
                if (length < 2 || marker === 0xda || marker === 0xd9) break;
                if (marker >= 0xc0 && marker <= 0xcf && ![0xc4, 0xc8, 0xcc].includes(marker)) {
                    return [data.getUint16(i + 5), data.getUint16(i + 3)];
                }
                i += length;
            }
        }
        if (type === "image/webp" && tag(0) === "RIFF" && tag(8) === "WEBP") {
            const chunk = tag(12);
            if (chunk === "VP8X" && !(data.getUint8(20) & 2)) {
                const side = i => 1 + data.getUint16(i, true) + 65536 * data.getUint8(i + 2);
                return [side(24), side(27)];
            }
            if (chunk === "VP8L" && data.getUint8(20) === 0x2f) {
                const bits = data.getUint32(21, true);
                return [(bits & 0x3fff) + 1, ((bits >>> 14) & 0x3fff) + 1];
            }
            if (chunk === "VP8 " && data.getUint16(23) === 0x9d01 && data.getUint8(25) === 0x2a) {
                return [data.getUint16(26, true) & 0x3fff, data.getUint16(28, true) & 0x3fff];
            }
        }
        throw new Error(formatError);
    }

    async function inspectImage(file) {
        if (file.size > 20 * MiB) throw new Error(sizeError);
        const extension = file.name.split(".").pop().toLowerCase();
        const type = imageTypes[extension];
        if (!file.size || !file.name.includes(".") || typeof type !== "string" ||
                (file.type && file.type !== "application/octet-stream" &&
                 file.type !== type && !(type === "image/jpeg" && file.type === "image/jpg"))) {
            throw new Error(formatError);
        }
        const data = new DataView(await file.slice(0, 512 * 1024).arrayBuffer());
        const [width, height] = imageDimensions(data, type);
        if (!width || !height) throw new Error(formatError);
        if (Math.max(width, height) > 10000 || width * height > 25000000) throw new Error(sizeError);
        return [width, height];
    }

    function fitsServer(file, width, height) {
        return file.size <= fileBudget && Math.max(width, height) <= 8192 && width * height <= 16000000;
    }

    async function optimizedCopy(image, current) {
        const { naturalWidth: width, naturalHeight: height } = image;
        const canvas = document.createElement("canvas");
        const scale = Math.min(1, 4096 / Math.max(width, height), Math.sqrt(6000000 / (width * height)));
        try {
            canvas.width = Math.max(1, Math.floor(width * scale));
            canvas.height = Math.max(1, Math.floor(height * scale));
            const context = canvas.getContext("2d");
            context.fillStyle = "white";
            context.fillRect(0, 0, canvas.width, canvas.height);
            context.imageSmoothingQuality = "high";
            context.drawImage(image, 0, 0, canvas.width, canvas.height);
            for (const quality of [0.92, 0.82, 0.72]) {
                const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", quality));
                if (!isCurrent(current)) return;
                if (!blob?.size || blob.type !== "image/jpeg") break;
                if (blob.size > fileBudget) continue;
                const stem = current.original.name.replace(/\.[^.]+$/, "").slice(0, 80);
                const copy = new File([blob], stem + "-optimized.jpg", { type: blob.type });
                const [w, h] = await inspectImage(copy);
                if (w === canvas.width && h === canvas.height && fitsServer(copy, w, h)) return copy;
                break;
            }
            throw new Error(copyError);
        } finally {
            canvas.width = canvas.height = 0;
        }
    }

    async function prepareImage(current) {
        if (!isCurrent(current)) return;
        const file = current.original;
        const [width, height] = await inspectImage(file);
        if (!isCurrent(current)) return;
        const image = new Image();
        const url = URL.createObjectURL(file);
        try {
            // Native photo decoding and drawImage honor EXIF orientation where supported.
            image.src = url;
            await image.decode();
            if (!isCurrent(current)) return;
            const { naturalWidth: w, naturalHeight: h } = image;
            if (!((w === width && h === height) || (w === height && h === width))) {
                throw new Error(formatError);
            }
            if (fitsServer(file, w, h)) return file;
            showStatus("Optimizing this receipt on your device…");
            return await optimizedCopy(image, current);
        } finally {
            image.removeAttribute("src");
            URL.revokeObjectURL(url);
        }
    }

    const provenance = new Map();
    let previewObjectUrl = null;
    let activeScan = null;
    let selection = null;
    let preparation = Promise.resolve();

    function isCurrent(current) {
        return current === selection && current.original === fileInput.files[0];
    }

    function showStatus(message, error = false) {
        if (selection?.file && selection.file !== selection.original) {
            message += "onformdata" in form
                ? " If attached, the optimized JPEG shown here will be saved."
                : " This browser cannot attach the optimized copy.";
        }
        statusBox.textContent = message;
        statusBox.className = message ? (error ? "form-error" : "flash") : "";
    }

    function recordEdit({ name, value }) {
        if (!Object.keys(FIELD_LABELS).includes(name)) return;
        const source = provenance.get(name)?.source;
        const correction = source === "ocr" || source === "corrected";
        provenance.set(name, { source: !value ? "cleared" : correction ? "corrected" : "entered" });
    }

    form.addEventListener("input", event => recordEdit(event.target));
    form.addEventListener("change", event => recordEdit(event.target));

    function clearAutomaticFields() {
        for (const [name, previous] of provenance) {
            if (previous.source !== "ocr") continue;
            const input = form.elements.namedItem(name);
            if (input.value === previous.value) {
                input.value = "";
                provenance.delete(name);
            } else {
                // Autofill and other controls can change values without an input event.
                recordEdit(input);
            }
        }
    }

    function resetSelection() {
        const file = fileInput.files[0];
        if (file && selection?.original === file && selection.file) return;
        activeScan?.abort();
        activeScan = null;
        clearAutomaticFields();
        selection = null;
        scanButton.textContent = scanLabel;
        scanButton.disabled = true;
        showStatus("");
        if (previewObjectUrl) {
            URL.revokeObjectURL(previewObjectUrl);
            previewObjectUrl = null;
        }
        previewImg.hidden = true;
        previewImg.removeAttribute("src");

        removeButton.hidden = !file;
        if (!file) return;
        const current = { original: file, file: null, preparing: true };
        selection = current;
        showStatus("Checking receipt image…");
        // Run just one decode/encode job at a time, even during rapid replacements.
        preparation = preparation.then(async () => {
            try {
                const ready = await prepareImage(current);
                if (!isCurrent(current)) return;
                previewObjectUrl = URL.createObjectURL(ready);
                previewImg.src = previewObjectUrl;
                previewImg.hidden = false;
                current.file = ready;
                scanButton.disabled = false;
                showStatus(ready === file ? "" : "Receipt optimized.");
            } catch (error) {
                if (!isCurrent(current)) return;
                const reason = [sizeError, formatError, copyError].includes(error.message)
                    ? error.message : copyError;
                showStatus(reason + " You can remove the image or save without attaching it.", true);
            } finally {
                current.preparing = false;
            }
        });
        return preparation;
    }

    fileInput.addEventListener("change", resetSelection);
    removeButton.addEventListener("click", () => {
        fileInput.value = "";
        if (retry) {
            retry.value = "0";
            document.getElementById("receipt-retry").hidden = true;
        }
        resetSelection();
        fileInput.focus();
    });

    // Only the explicit camera action requests capture. The picker stays available.
    if ("capture" in fileInput) {
        cameraButton.hidden = false;
        cameraButton.addEventListener("click", () => {
            fileInput.setAttribute("capture", "environment");
            fileInput.click();
            fileInput.removeAttribute("capture");
        });
    }

    function readyFile() {
        return selection && isCurrent(selection) ? selection.file : null;
    }

    // Native multipart submission must use exactly the File shown and scanned.
    form.addEventListener("formdata", ({ formData }) => {
        const file = readyFile();
        if (attach.checked && file) formData.set("receipt_image", file);
        else formData.delete("receipt_image");
    });
    form.addEventListener("submit", (event) => {
        const original = fileInput.files[0];
        const file = readyFile();
        if (selection?.preparing || activeScan) {
            event.preventDefault();
            showStatus("Wait for the receipt to finish processing or remove the image.");
        } else if (attach.checked && (original || selection) && !file) {
            event.preventDefault();
            fileInput.focus();
            showStatus("Choose a valid receipt, remove the image or uncheck the attachment option.", true);
        } else if (original && !("onformdata" in form)) {
            // Older browsers cannot replace the original in the native request.
            if (attach.checked && file !== original) {
                event.preventDefault();
                showStatus("Choose a smaller photo or uncheck attachment.", true);
            } else if (!attach.checked) {
                fileInput.disabled = true;
                setTimeout(() => { fileInput.disabled = false; }, 0);
            }
        }
    });

    scanButton.addEventListener("click", async () => {
        const file = readyFile();
        if (!file || activeScan || scanButton.disabled) return;

        const scan = new AbortController();
        activeScan = scan;
        const formData = new FormData();
        formData.append("receipt_image", file);
        formData.append("csrf_token", form.elements.namedItem("csrf_token").value);
        scanButton.disabled = true;
        scanButton.textContent = "Scanning…";
        showStatus("Scanning receipt and extracting details…");

        try {
            const response = await fetch(scanButton.dataset.scanUrl, {
                method: "POST",
                body: formData,
                signal: scan.signal,
                headers: { Accept: "application/json" },
            });
            const payload = await response.json().catch(() => null);
            if (activeScan !== scan || readyFile() !== file) return;
            if (!response.ok || !payload?.fields) {
                showStatus(payload?.error || "Could not scan the receipt. Reload the page or enter details manually.", true);
                return;
            }

            const filledNames = [];
            for (const [fieldName, label] of Object.entries(FIELD_LABELS)) {
                const value = payload.fields[fieldName];
                const input = form.elements.namedItem(fieldName);
                if (!input || value == null || !String(value).trim()) continue;
                const previous = provenance.get(fieldName);
                const untouched = previous?.source === "ocr" && input.value === previous.value;
                if (!untouched && (previous || input.value)) continue;
                const oldValue = input.value;
                input.value = String(value);
                if (!input.value || input.validity?.valid === false) {
                    input.value = oldValue;
                    continue;
                }
                provenance.set(fieldName, { source: "ocr", value: input.value });
                filledNames.push(label);
            }
            showStatus(filledNames.length
                ? `Filled ${filledNames.join(", ")}. Review the details before saving.`
                : "No new fields filled. Existing values and edits were kept.");
        } catch {
            if (activeScan === scan) {
                showStatus("Connection error. Try again or enter details manually.", true);
            }
        } finally {
            if (activeScan === scan) {
                activeScan = null;
                scanButton.disabled = false;
                scanButton.textContent = scanLabel;
            }
        }
    });

    resetSelection();
});
