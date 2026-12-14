// Warranty Guard client-side enhancements

document.addEventListener("DOMContentLoaded", () => {
    const fileInput = document.getElementById("receipt_image");
    const scanButton = document.getElementById("scan-receipt-btn");
    const statusBox = document.getElementById("scan-status");
    const previewImg = document.getElementById("receipt-preview");

    if (!fileInput || !scanButton || !statusBox) {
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

    let previewObjectUrl = null;

    function showStatus(message, type) {
        statusBox.textContent = message;
        statusBox.className = `scan-status scan-status-${type}`;
        statusBox.hidden = false;
    }

    fileInput.addEventListener("change", () => {
        if (previewObjectUrl) {
            URL.revokeObjectURL(previewObjectUrl);
            previewObjectUrl = null;
        }
        const file = fileInput.files && fileInput.files[0];
        if (!file) {
            if (previewImg) {
                previewImg.hidden = true;
                previewImg.removeAttribute("src");
            }
            return;
        }
        if (previewImg && file.type && file.type.startsWith("image/")) {
            previewObjectUrl = URL.createObjectURL(file);
            previewImg.src = previewObjectUrl;
            previewImg.hidden = false;
        }
        statusBox.hidden = true;
    });

    scanButton.addEventListener("click", async () => {
        const file = fileInput.files && fileInput.files[0];
        if (!file) {
            showStatus("Please select or capture a receipt image first.", "error");
            return;
        }

        const form = fileInput.closest("form");
        const csrfInput = form ? form.querySelector('input[name="csrf_token"]') : null;
        const scanUrl = scanButton.dataset.scanUrl || "/items/scan-receipt";

        const formData = new FormData();
        formData.append("receipt_image", file);
        if (csrfInput && csrfInput.value) {
            formData.append("csrf_token", csrfInput.value);
        }

        const originalLabel = scanButton.textContent;
        scanButton.disabled = true;
        scanButton.textContent = "Scanning...";
        showStatus("Scanning receipt image and extracting details...", "info");

        try {
            const response = await fetch(scanUrl, {
                method: "POST",
                body: formData,
                headers: { Accept: "application/json" },
            });

            let payload = {};
            try {
                payload = await response.json();
            } catch (_err) {
                payload = {};
            }

            if (!response.ok) {
                const errMsg =
                    payload.error ||
                    "Could not scan the receipt image. Please enter the purchase details manually.";
                showStatus(errMsg, "error");
                return;
            }

            const fields = payload.fields || {};
            const filledNames = [];

            Object.entries(fields).forEach(([fieldName, value]) => {
                if (value === null || value === undefined || value === "") {
                    return;
                }
                const input = document.getElementById(fieldName);
                if (!input) {
                    return;
                }
                input.value = String(value);
                input.classList.add("field-autofilled");
                filledNames.push(FIELD_LABELS[fieldName] || fieldName);
            });

            if (filledNames.length === 0) {
                showStatus(
                    "No purchase fields could be recognized. Please enter the details manually.",
                    "error"
                );
                return;
            }

            showStatus(
                `Auto-filled: ${filledNames.join(", ")}. Please review and correct any details before saving.`,
                "success"
            );
        } catch (_err) {
            showStatus(
                "Network error while scanning receipt. You can still enter purchase details manually.",
                "error"
            );
        } finally {
            scanButton.disabled = false;
            scanButton.textContent = originalLabel;
        }
    });
});
