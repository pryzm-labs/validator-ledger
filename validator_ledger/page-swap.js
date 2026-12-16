// Opens a month, switches a tab or saves a form in place: fetch the page, swap a region, keep the address in step.
// Anything unexpected falls back to an ordinary page load, so the links work exactly as before without this script.
(() => {
  const still = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
  const loaded = new Set([...document.scripts].map(script => script.getAttribute("src")).filter(Boolean));
  let busy = false;
  // A refused ordinary post is shown at /action, an address that only answers a post. That page keeps its own
  // history entry, and its links load the ordinary way, so Back never asks the server for /action.
  const answer = () => location.pathname === "/action";
  // month-picker.js tracks unsaved edits on pages with forms; true means go ahead.
  const discard = (message, except) => window.ledgerDiscard ? window.ledgerDiscard(message, except) : true;
  // month-picker.js leaves in-place links to this script, which asks before it swaps.
  window.ledgerSwaps = true;

  // Scripts parsed from a fetched page never run; start the ones this page has not run yet.
  function startScripts(region) {
    for (const parsed of region.querySelectorAll("script[src]")) {
      const src = parsed.getAttribute("src");
      if (loaded.has(src)) continue;
      loaded.add(src);
      const script = document.createElement("script");
      script.src = src;
      script.integrity = parsed.integrity;
      parsed.replaceWith(script);
    }
  }

  function slide(element, opening) {
    if (!element || still()) return Promise.resolve();
    const full = element.scrollHeight + "px";
    const frames = opening ? [{ height: "0px", opacity: 0 }, { height: full, opacity: 1 }]
                           : [{ height: full, opacity: 1 }, { height: "0px", opacity: 0 }];
    const duration = opening ? 260 : 200;
    element.style.overflow = "hidden";
    const motion = element.animate(frames, { duration, easing: "cubic-bezier(.2,.7,.2,1)" });
    // A background tab pauses animations; never let one hold up the page.
    const late = new Promise(resolve => setTimeout(resolve, duration + 150));
    return Promise.race([motion.finished.catch(() => {}), late]).then(() => {
      motion.finish();
      element.style.overflow = "";
    });
  }

  // The swap selector names the main region first, then any regions that must stay in step with it.
  async function swap(href, selector, push) {
    const target = new URL(href, location.href);
    const response = await fetch(target, { credentials: "same-origin", headers: { Accept: "text/html" } });
    // A sign-in prompt, an error page or a redirect elsewhere is shown by a normal load instead.
    if (!response.ok || new URL(response.url).pathname !== target.pathname) throw new Error("not swappable");
    const next = new DOMParser().parseFromString(await response.text(), "text/html");
    const pairs = selector.split(",").map(part => [document.querySelector(part), next.querySelector(part)]);
    const [current, incoming] = pairs[0];
    if (!incoming || !current) throw new Error("not swappable");

    const months = current.id === "months";
    const wasOpen = current.querySelector(".month-editor .editor-body");
    if (months) await slide(wasOpen, false);
    const replace = () => {
      for (const [here, there] of pairs) {
        if (!here || !there) continue;
        here.replaceWith(there);
        startScripts(there);
        if (there !== incoming) document.dispatchEvent(new CustomEvent("ledger:content", { detail: there }));
      }
    };
    if (!months && document.startViewTransition && !still()) await document.startViewTransition(replace).updateCallbackDone;
    else replace();

    document.title = next.title;
    if (push) history.pushState({ swap: selector }, "", target);
    shown = place(location.href);
    document.dispatchEvent(new CustomEvent("ledger:content", { detail: incoming }));

    const opened = incoming.querySelector(".month-editor .editor-body");
    if (months && opened) {
      opened.tabIndex = -1;
      opened.focus({ preventScroll: true });
      // Leave the view alone unless the form would start off screen or at its very bottom edge.
      const top = opened.getBoundingClientRect().top;
      if (top < 0 || top > innerHeight - 160) {
        incoming.querySelector("tr.is-open")?.scrollIntoView({ block: "start", behavior: still() ? "auto" : "smooth" });
      }
      await slide(opened, true);
    } else if (months) {
      incoming.querySelector(`#${CSS.escape(target.hash.slice(1) || "months")} a`)?.focus({ preventScroll: true });
    } else {
      incoming.querySelector('.view-nav [aria-current="page"]')?.focus({ preventScroll: true });
    }
  }

  async function go(href, selector, push) {
    // A second click while a swap runs is not lost: it loads its page the ordinary way.
    if (busy) return location.assign(href);
    busy = true;
    try {
      await swap(href, selector, push);
    } catch {
      location.assign(href);
    } finally {
      busy = false;
    }
  }

  // Saves a form in place: post it, then show the same region of the page the server answers with, where it was.
  // A save redirects to its page; a refused one (400) answers with the page and the message beside the field.
  async function save(form, submitter) {
    let body;
    try { body = new FormData(form, submitter); } catch { body = new FormData(form); }
    const action = form.querySelector("input[name=action]")?.value || "";
    let response;
    try {
      // Read the attribute: the form's hidden "action" field shadows form.action.
      response = await fetch(new URL(form.getAttribute("action"), location.href), { method: "POST", body, credentials: "same-origin" });
    } catch {
      // Nothing reached the server: send the form the ordinary way.
      return HTMLFormElement.prototype.submit.call(form);
    }
    const text = await response.text();
    const target = new URL(response.url);
    const landed = response.ok && response.redirected && target.origin === location.origin && target.pathname === location.pathname;
    const next = new DOMParser().parseFromString(text, "text/html");
    const here = document.querySelector(form.dataset.swap), there = next.querySelector(form.dataset.swap);
    // A refusal is shown in place only when it is this form again, with its message and what was typed.
    const refused = response.status === 400 && there?.querySelector(`input[name=action][value="${action}"]`);
    if (!here || !there || !(landed || refused)) {
      if (response.ok) return location.assign(response.url);    // saved, but the answer is another page
      // Refused without its form (another validator, an expired page): nothing was saved, so the ordinary post shows
      // the same answer at an address the Back button returns from.
      if (response.status >= 400 && response.status < 500) return HTMLFormElement.prototype.submit.call(form);
      // The server failed part way: keep the page and what was typed, and say so beside the form's buttons.
      document.querySelector(".save-failure")?.remove();
      const failure = document.createElement("p");
      failure.className = "notice save-failure";
      failure.setAttribute("role", "alert");
      failure.tabIndex = -1;
      failure.textContent = `The dashboard could not finish this save (error ${response.status}). ` +
        "Reload the page to see what was saved.";
      const actions = submitter?.closest(".actions");
      if (actions) actions.before(failure);
      else form.append(failure);
      failure.focus({ preventScroll: true });
      return;
    }
    const top = scrollY;
    here.replaceWith(there);
    startScripts(there);
    document.title = next.title;
    if (landed) {
      // The address names the view, not the save, so a reload does not announce it again.
      const url = new URL(response.url);
      url.searchParams.delete("saved");
      url.hash = location.hash;
      history.replaceState({ swap: ".page" }, "", url);
      shown = place(location.href);
    }
    scrollTo({ top, behavior: "instant" });
    // A toast that arrives inside the new page is not announced, so its words go to the status region that stays.
    const toast = there.querySelector(".toast"), announce = document.getElementById("ledger-announce");
    if (toast && announce) {
      announce.textContent = "";
      setTimeout(() => { announce.textContent = toast.textContent; }, 100);
    }
    document.dispatchEvent(new CustomEvent("ledger:content", { detail: there }));
    // Keyboard focus returns to the form that was saved, or to the message that refused it, without moving the view.
    const home = form.closest(".month-editor") ? ".month-editor .editor-title" : form.closest("#recurring") ? "#recurring h2" : "h1";
    const focus = there.querySelector('[aria-invalid="true"], form [role="alert"]') || there.querySelector(home);
    if (focus) {
      if (!focus.matches("input, select, textarea")) focus.tabIndex = -1;
      focus.focus({ preventScroll: true });
    }
  }

  document.addEventListener("submit", async event => {
    const form = event.target;
    if (!form.matches("form[data-swap]") || event.defaultPrevented) return;
    if (busy) {
      event.preventDefault();
      window.ledgerNotSending?.();
      return;
    }
    event.preventDefault();
    // Showing the answer replaces every form on the page; edits typed into another one are asked about first.
    if (!discard("Discard unsaved changes in the other form?", form)) {
      window.ledgerNotSending?.();
      return;
    }
    busy = true;
    try {
      await save(form, event.submitter);
    } catch {
      // The server answered but the page could not be shown in place: load the current view again.
      location.assign(location.href);
    } finally {
      busy = false;
    }
  });

  document.addEventListener("click", event => {
    const link = event.target.closest("a[data-swap]");
    if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey ||
        event.altKey || answer() || new URL(link.href, location.href).origin !== location.origin) return;
    // A link to the view already shown (the open month's own name) only jumps within the page.
    if (place(link.href) === shown) return;
    // Asked before anything is fetched, so Cancel keeps this view and its edits.
    if (!discard("Discard unsaved changes?")) {
      event.preventDefault();
      return;
    }
    event.preventDefault();
    go(link.href, link.dataset.swap, true);
  });

  // The address without its fragment: a change of fragment alone is a jump within the page, not a new view.
  function place(href) {
    const url = new URL(href, location.href);
    return url.pathname + url.search;
  }
  let shown = place(location.href);
  if (!answer()) history.replaceState({ swap: document.querySelector("[data-swap]")?.dataset.swap }, "");
  window.addEventListener("popstate", event => {
    if (place(location.href) === shown) return;
    if (!discard("Discard unsaved changes?")) {
      // Stay on the view that holds the edits.
      history.pushState({ swap: event.state?.swap }, "", shown);
      return;
    }
    const selector = event.state?.swap;
    if (selector && document.querySelector(selector.split(",")[0])) go(location.href, selector, false);
    else location.reload();
  });
})();
