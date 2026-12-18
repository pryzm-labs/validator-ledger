// Forms: any page with a form asks before it is left with unsaved edits, and a slow post says it is working.
(() => {
  const selector = "form[method=post]";
  // What a form holds: files by name, and fields that wait disabled during a fetch too, so enabling them is no edit.
  const values = form => JSON.stringify([...form.elements].map(field =>
    field.type === "file" ? [...field.files].map(file => file.name)
      : field.type === "checkbox" || field.type === "radio" ? field.checked : field.value));
  // What each form held when it appeared; page-swap.js announces forms that arrive later.
  const initial = new WeakMap();
  // A form the server refused holds typed values that were never saved, so it starts out changed.
  const refused = form => form.querySelector("[data-rejection]") !== null;
  const remember = root => {
    for (const form of root.querySelectorAll(selector)) if (!initial.has(form)) initial.set(form, refused(form) ? "" : values(form));
  };
  remember(document);
  // Once the operator agrees to discard, leaving does not ask again; forms that arrive in place start afresh.
  let discarded = false;
  document.addEventListener("ledger:content", event => {
    discarded = false;
    remember(event.detail);
  });
  const changed = except => [...document.querySelectorAll(selector)]
    .some(form => form !== except && initial.has(form) && values(form) !== initial.get(form));
  // retrieval-progress.js asks this before it reloads the page at the end of a fetch.
  window.ledgerUnsaved = changed;
  // page-swap.js asks through this before Back, Forward or a save in place replaces forms. True means go ahead.
  window.ledgerDiscard = (message, except) => !changed(except) || (discarded = window.confirm(message));

  // The form being sent saves its own edits, whether in place or as an ordinary post.
  let sending = null;
  document.addEventListener("submit", event => {
    sending = event.target;
  }, true);
  // page-swap.js calls this when it holds a save back, so that form's edits still count when leaving.
  window.ledgerNotSending = () => { sending = null; };

  // A slow ordinary post: a button with data-busy says what is happening until the next page arrives.
  document.addEventListener("submit", event => {
    const button = event.submitter;
    if (!button?.dataset.busy || event.defaultPrevented) return;
    if (button.getAttribute("aria-disabled") === "true") {
      event.preventDefault();    // already sent: a second press would send it twice
      return;
    }
    button.dataset.label = button.textContent;
    button.textContent = button.dataset.busy;
    button.setAttribute("aria-disabled", "true");
  });
  // Back to this page from the browser's memory: the button reads as it did.
  window.addEventListener("pageshow", () => {
    for (const button of document.querySelectorAll("button[data-label]")) {
      button.textContent = button.dataset.label;
      button.removeAttribute("aria-disabled");
      delete button.dataset.label;
    }
  });
  window.addEventListener("beforeunload", event => {
    if (discarded || !changed(sending)) return;
    event.preventDefault();
    event.returnValue = "";
  });

  document.addEventListener("click", event => {
    const link = event.target.closest("a[href]");
    if (!link || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return;
    }
    const target = new URL(link.href, location.href);
    // A link that loads a page is left to the browser's prompt; one to this same view replaces nothing.
    const here = target.pathname === location.pathname && target.search === location.search;
    // page-swap.js asks about in-place links itself, before it starts the swap.
    if (!link.matches("[data-swap]") || here || window.ledgerSwaps) {
      return;
    }
    if (!window.ledgerDiscard("Discard unsaved changes?")) {
      event.preventDefault();
    }
  });
})();
