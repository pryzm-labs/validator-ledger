// Keep explanatory notes outside the table's scrolling region.
(() => {
  // Wire up the page, and again whenever page-swap.js brings in new content.
  function wire(root) {
    for (const form of root.querySelectorAll("form[data-auto-submit]")) {
      form.querySelector("select").addEventListener("change", () => form.requestSubmit());
    }
    for (const button of root.querySelectorAll("[data-table-note]")) button.hidden = false;
  }
  wire(document);
  document.addEventListener("ledger:content", event => wire(event.detail));

  const tooltip = document.createElement("span");
  tooltip.className = "table-tooltip";
  // The button already exposes the note to assistive technology.
  tooltip.setAttribute("aria-hidden", "true");
  tooltip.hidden = true;
  document.body.append(tooltip);

  let active;
  let pinned = false;
  let timer;

  function hide() {
    clearTimeout(timer);
    tooltip.hidden = true;
    active = null;
    pinned = false;
  }

  function place() {
    if (!active) return;
    const rect = active.getBoundingClientRect();
    const scroll = active.closest(".table-scroll")?.getBoundingClientRect();
    const width = document.documentElement.clientWidth;
    if (rect.bottom <= 0 || rect.top >= innerHeight || rect.right <= 0 || rect.left >= width ||
        (scroll && (rect.left < scroll.left || rect.right > scroll.right))) {
      hide();
      return;
    }
    const left = rect.left + (rect.width - tooltip.offsetWidth) / 2;
    const below = rect.bottom + 5;
    const top = below + tooltip.offsetHeight <= innerHeight - 8 ? below : rect.top - tooltip.offsetHeight - 5;
    tooltip.style.left = Math.max(8, Math.min(left, width - tooltip.offsetWidth - 8)) + "px";
    tooltip.style.top = Math.max(8, top) + "px";
  }

  function show(button) {
    clearTimeout(timer);
    if (active !== button) pinned = false;
    active = button;
    tooltip.textContent = button.getAttribute("aria-label");
    tooltip.hidden = false;
    place();
  }

  function hideSoon() {
    clearTimeout(timer);
    if (!pinned) timer = setTimeout(hide, 180);
  }

  document.addEventListener("pointerover", event => {
    if (event.pointerType !== "mouse") return;
    const button = event.target.closest("[data-table-note]");
    if (tooltip.contains(event.target)) clearTimeout(timer);
    else if (button && !pinned) show(button);
  });
  document.addEventListener("pointerout", event => {
    if (!active || event.pointerType !== "mouse" || active.matches(":focus-visible")) return;
    if ((tooltip.contains(event.target) || active.contains(event.target)) &&
        !tooltip.contains(event.relatedTarget) && !active.contains(event.relatedTarget)) hideSoon();
  });
  document.addEventListener("focusin", event => {
    const button = event.target.closest("[data-table-note]");
    if (button?.matches(":focus-visible")) show(button);
  });
  document.addEventListener("focusout", event => {
    if (event.target === active && !active.matches(":hover")) hide();
  });
  document.addEventListener("click", event => {
    const button = event.target.closest("[data-table-note]");
    if (button && (button !== active || !pinned)) {
      show(button);
      pinned = Boolean(active);
    } else if (!tooltip.contains(event.target)) hide();
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape") hide();
  });
  window.addEventListener("resize", place);
  document.addEventListener("scroll", place, true);
})();
