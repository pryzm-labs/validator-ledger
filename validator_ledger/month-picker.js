// An open month or recurring form asks before a link on the Monthly ledger discards unsaved changes.
(() => {
  const selector = ".month-editor form[method=post], #recurring form[method=post]";
  const values = form => new URLSearchParams(new FormData(form)).toString();
  // What each form held when it appeared; page-swap.js announces forms that arrive later.
  const initial = new WeakMap();
  // A form the server refused holds typed values that were never saved, so it starts out changed.
  const refused = form => form.querySelector('[aria-invalid="true"], [role="alert"]') !== null;
  const remember = root => {
    for (const form of root.querySelectorAll(selector)) if (!initial.has(form)) initial.set(form, refused(form) ? "" : values(form));
  };
  remember(document);
  document.addEventListener("ledger:content", event => remember(event.detail));
  const changed = except => [...document.querySelectorAll(selector)]
    .some(form => form !== except && initial.has(form) && values(form) !== initial.get(form));
  // page-swap.js asks this before Back or Forward replaces a form, and before a save in place replaces the others.
  window.ledgerUnsaved = changed;

  document.addEventListener("click", event => {
    const link = event.target.closest("a[href]");
    if (!link || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return;
    }
    const target = new URL(link.href, location.href);
    // A link to another page is left alone; a jump within this view keeps the edits.
    // A rejected save is shown at /action, so the ledger's own path is named here.
    const here = location.pathname === "/monthly" && target.search === location.search && target.hash;
    if (target.pathname !== "/monthly" || here) {
      return;
    }
    if (changed() && !window.confirm("Discard unsaved changes?")) {
      event.preventDefault();
    }
  });
})();
