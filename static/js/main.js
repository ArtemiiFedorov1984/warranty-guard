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
