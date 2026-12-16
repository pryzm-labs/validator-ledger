// Update the server-rendered retrieval progress.
(() => {
  const first = document.querySelector("[data-retrieval]");
  if (!first) return;
  const job = first.dataset.retrieval;

  // What every form on the page would submit, as it was when the page loaded.
  const forms = Array.from(document.querySelectorAll('form[method="post"]'));
  // A chosen file counts by its name: FormData would show every file as "[object File]".
  const filled = (form) => JSON.stringify([...new FormData(form)].map(([name, value]) =>
    [name, typeof value === "string" ? value : value.name]));
  const loaded = forms.map(filled);
  // A page showing a rejected save holds typed values from the start, and has no address of its own to reload.
  // A save in place replaces the forms, so the ones on the page now are asked too (month-picker.js answers for them).
  const unsaved = () => location.pathname === "/action" || forms.some((form, index) => filled(form) !== loaded[index])
    || Boolean(window.ledgerUnsaved?.());

  function show(id, text) {
    const element = document.getElementById(id);
    if (element.textContent !== text) element.textContent = text;
  }

  async function poll() {
    // A save in place swaps the page, so the panel is found again each time.
    const panel = document.querySelector("[data-retrieval]") || first;
    const meter = panel.querySelector("progress");
    const connection = document.getElementById("retrieval-connection");
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch("/retrieval-status?job=" + encodeURIComponent(job), {
        cache: "no-store", credentials: "same-origin", signal: controller.signal,
      });
      if (!response.ok) throw new Error("Status unavailable");
      const status = await response.json();
      if (status.state !== "Running") {
        const url = new URL(panel.dataset.page || location.href, location.href);
        url.searchParams.set("retrieval", job);
        // The reload returns to the section the operator was reading.
        url.hash = location.hash;
        if (unsaved()) {
          // Keep what was typed: enable the forms that were waiting and offer the reload.
          for (const group of document.querySelectorAll("fieldset.waiting, button.waiting")) {
            group.disabled = false;
            group.removeAttribute("title");
          }
          for (const line of document.querySelectorAll("form .busy-line")) line.hidden = true;
          const step = document.getElementById("retrieval-step");
          step.textContent = "Fetch finished. ";
          const link = document.createElement("a");
          link.href = url.href;
          link.textContent = "Reload to see the results";
          step.append(link);
          if (meter.max) meter.value = meter.max;
          return;
        }
        if (url.href === location.href) location.reload();
        else location.replace(url.href);
        return;
      }
      if (status.total > 0) {
        meter.max = status.total;
        meter.value = status.completed;
        show("retrieval-count", status.completed.toLocaleString() + " of " +
             status.total.toLocaleString() + " epochs checked");
      } else {
        meter.removeAttribute("value");
        show("retrieval-count", "");
      }
      show("retrieval-step", status.message);
      show("retrieval-gaps", status.gaps ? status.gaps +
           (status.gaps === 1 ? " epoch" : " epochs") + " with coverage gaps" : "");
      const elapsed = Math.max(0, Math.floor(Date.now() / 1000) - status.started);
      show("retrieval-elapsed", "Elapsed " + Math.floor(elapsed / 60) + "m " + elapsed % 60 + "s");
      connection.hidden = true;
    } catch {
      connection.hidden = false;
      show("retrieval-connection", "Connection to the local dashboard lost. Reconnecting…");
    } finally {
      clearTimeout(timeout);
    }
    setTimeout(poll, 2000);
  }
  poll();
})();
