/* Limdex Adurite Helper. No account, payment or purchase actions. */
(() => {
  "use strict";

  const home = "https://adurite.com/";
  const cards = '[class*="card_root"], article[data-item-id], article[data-limited-id]';
  const listings = 'label[class*="tradeListingItem"], label[data-listing-id]';

  function readAlert() {
    const { href, hash } = location;
    if (window !== window.top || href !== home + hash || href.length > 512 ||
        !hash.startsWith("#limdex=1&") || /%(?![0-9a-f]{2})/i.test(hash)) return;
    const entries = new URLSearchParams(hash.slice(1));
    const allowed = ["limdex", "id", "kind", "cents", "name", "listing"];
    for (const key of entries.keys()) {
      if (!allowed.includes(key) || entries.getAll(key).length !== 1) return;
    }
    const { id, kind, cents, name, listing } = Object.fromEntries(entries);
    if (!/^[1-9]\d{0,19}$/.test(id) || !["asset", "bundle"].includes(kind) ||
        !/^[1-9]\d{0,11}$/.test(cents) || !name || name.trim() !== name ||
        [...name].length > 120 || /[\p{Cc}\p{Bidi_Control}\uFFFD]/u.test(name) ||
        (listing !== undefined && !/^[A-Za-z0-9_-]{1,64}$/.test(listing))) return;
    return { id, kind, cents: Number(cents), name, listing };
  }

  const target = readAlert();
  if (!target) return;

  // Consume this navigation once. Refresh and Back should behave normally.
  history.replaceState(history.state, "", home);
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start, { once: true });
  } else {
    start();
  }

  function visible(el) {
    return !el.closest('[hidden], [inert], [aria-hidden="true"]') &&
      el.checkVisibility({ visibilityProperty: true, opacityProperty: true });
  }

  const otherCurrencies = new Set(Intl.supportedValuesOf("currency"));
  otherCurrencies.delete("USD");

  function matchesPrice(el) {
    // A range, crossed-out price or ambiguous currency needs manual review.
    const text = el.innerText;
    if (el.closest('[aria-disabled="true"], :disabled') || el.querySelector("del, s, :disabled") ||
        /\b(sold|unavailable|expired|out of stock)\b/i.test(text) || text.split("$").length !== 2 ||
        /(?:[-–—−~…]|\bto)\s*(?:US)?\$/i.test(text)) return false;
    const amount = /(?:^|[^\w$-])(?:US)?\$\s*((?:[1-9]\d{0,2}(?:,\d{3})+|[1-9]\d*|0))(?:\.(\d{1,2}))?(?:USD)?(?![\w.,])/i.exec(text);
    if (!amount) return false;
    const after = text.slice(amount.index + amount[0].length);
    const before = text.slice(0, text.indexOf("$"));
    if (/\b(?:from|starting at|at least|minimum|min\.?|about|around|approx\.?)\s*(?:USD?)?\s*$/i.test(before) ||
        /[<>≤≥≈]\s*(?:USD?)?\s*$/i.test(before) ||
        /^\s*(?:USD\s*)?(?:\+|or more\b|and up\b|minimum\b|(?:[-–—−~…/]|\bto\b)\s*\d)/i.test(after)) return false;
    const prefix = before.match(/\b([a-z]{3})\s*$/i)?.[1];
    const suffix = after.match(/^\s*([a-z]{3})\b/i)?.[1];
    if ([prefix, suffix].some(code => code && otherCurrencies.has(code.toUpperCase()))) return false;
    const cents = Number(amount[1].replaceAll(",", "")) * 100 + Number((amount[2] || "").padEnd(2, "0"));
    return cents === target.cents;
  }

  function matchesItem(el, requireId = true) {
    const { itemId, limitedId, limitedType, itemType, itemKind } = el.dataset;
    const ids = [itemId, limitedId].filter(v => v !== undefined);
    const kinds = [limitedType, itemType, itemKind].filter(v => v !== undefined);
    for (const image of el.querySelectorAll("img[src]")) {
      let src;
      try { src = new URL(image.src); } catch { continue; }
      // A thumbnail can supply the ID, but a width or timestamp cannot.
      const path = src.pathname.match(/\/(?:(asset|bundle)s?[-_/])?(\d+)(?:\.\w+)?$/i);
      if (path) {
        ids.push(path[2]);
        if (path[1]) kinds.push(path[1]);
      }
      for (const [key, value] of src.searchParams) {
        const field = /^(asset|bundle|item|limited)?id$/i.exec(key);
        if (field) {
          ids.push(value);
          if (/^(asset|bundle)$/i.test(field[1])) kinds.push(field[1]);
        }
      }
    }
    // Ambiguous IDs or conflicting asset and bundle evidence fail closed.
    return (!requireId || ids.length > 0) && ids.every(id => id === target.id) &&
      kinds.every(kind => kind.toLowerCase() === target.kind);
  }

  function matchesListing(el) {
    // Many listing rows only expose a price after the user has opened an
    // exact card. Reject any contradictory identity on the row or its panel.
    if (!matchesItem(el, false)) return false;
    const context = el.parentElement?.closest(
      "[data-item-id], [data-limited-id], [data-item-type], [data-limited-type], [data-item-kind]"
    );
    if (context && !matchesItem(context, false)) return false;
    const ids = [el.dataset.listingId, el.dataset.optionId,
      el.querySelector('input[type="radio"][value]')?.value].filter(v => v !== undefined);
    return (!target.listing || (ids.length && ids.every(id => id === target.listing))) &&
      matchesPrice(el);
  }

  function searchBox(el) {
    if (!["search", "text"].includes(el.type) || el.readOnly || el.matches(":disabled") ||
        /account|user|email|password/i.test([el.name, el.id, el.className, el.ariaLabel].join(" "))) return false;
    return /^search(?: (?:for )?(?:items?|limiteds?|listings?|market(?:place)?|by name))?[\s.…]*$/i
      .test((el.placeholder || el.ariaLabel || "").trim()) && visible(el);
  }

  function start() {
    if (location.href !== home || !document.body) return;
    const box = document.createElement("aside");
    box.id = "limdex-adurite-helper";
    box.setAttribute("aria-label", "Limdex Adurite Helper");
    const shadow = box.attachShadow({ mode: "open" });
    const css = document.createElement("style");
    css.textContent = [
      ":host { all: initial; position: fixed; inset: auto 10px 12px; max-width: 32rem;",
      "margin: auto; max-height: 50dvh; overflow: auto; z-index: 2147483647; color-scheme: light dark }",
      "div { display: flex; gap: 12px; align-items: center; padding: 12px 16px;",
      "border: 1px solid GrayText; border-radius: 12px; background: Canvas; color: CanvasText;",
      "box-shadow: 0 3px 20px #0003; font: 14px/1.4 system-ui, sans-serif }",
      "p { flex: 1; margin: 0; overflow-wrap: anywhere } strong, span { display: block }",
      "button { font: inherit; padding: 6px; min-height: 44px; cursor: pointer }"
    ].join(" ");
    const row = document.createElement("div");
    const message = document.createElement("p");
    message.setAttribute("role", "status");
    const title = document.createElement("strong");
    title.textContent = target.name + " · " + (target.cents / 100).toLocaleString("en-US", {
      style: "currency", currency: "USD"
    });
    const status = document.createElement("span");
    const dismiss = document.createElement("button");
    dismiss.type = "button";
    dismiss.textContent = "Dismiss";
    dismiss.addEventListener("click", close);
    message.append(title, status);
    row.append(message, dismiss);
    shadow.append(css, row);
    document.body.append(box);

    const listeners = new AbortController();
    const options = { capture: true, signal: listeners.signal };
    let search, selected, oldOutline, timer, reviewing = false, scrolled = false;
    const observer = new MutationObserver(() => {
      if (!timer) timer = setTimeout(update, 100);
    });
    const timeout = setTimeout(() => {
      stop();
      status.textContent = "Lookup ended. Check current listings manually.";
    }, 30000);

    function mark(el) {
      if (el === selected) return;
      if (selected) {
        selected.style.setProperty("outline", ...oldOutline);
        selected.removeAttribute("data-limdex-match");
      }
      selected = el;
      if (!selected) return;
      oldOutline = [el.style.outline, el.style.getPropertyPriority("outline")];
      el.style.setProperty("outline", "3px solid #168bff", "important");
      el.setAttribute("data-limdex-match", reviewing ? "listing" : "item");
      if (!scrolled) el.scrollIntoView({ block: "center", behavior: "instant" });
      scrolled = true;
    }

    function stop() {
      observer.disconnect();
      listeners.abort();
      clearTimeout(timer);
      clearTimeout(timeout);
      mark(null);
    }

    function close() {
      stop();
      box.remove();
    }

    function update() {
      timer = null;
      if (location.href !== home || !box.isConnected) return close();
      if (!reviewing && !search) {
        const fields = [...document.querySelectorAll("input")].filter(searchBox);
        if (fields.length === 1) {
          search = fields[0];
          if (search.value || search === document.activeElement) {
            stop();
            status.textContent = "Your search is open. Check listings manually.";
            return;
          }
          const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
          setter.call(search, target.name);
          search.dispatchEvent(new Event("input", { bubbles: true }));
        }
      }
      const candidates = [...document.querySelectorAll(reviewing ? listings : cards)]
        .filter(el => reviewing ? visible(el) && matchesListing(el) : matchesItem(el) && visible(el) && matchesPrice(el));
      mark(candidates.length === 1 ? candidates[0] : null);
      if (candidates.length > 1) status.textContent = "Multiple matches. Compare listings manually.";
      else if (!selected) status.textContent = "No exact match yet. The price or availability may have changed.";
      else if (reviewing) status.textContent = "Check the highlighted listing, seller and price before you decide.";
      else status.textContent = "Open the highlighted item to compare listings.";
    }

    // Only look at listings when the user opens the exact card. Never click
    // a result, select a radio button or confirm a listing on the user's behalf.
    document.addEventListener("click", event => {
      if (!event.isTrusted || event.composedPath().includes(box)) return;
      if (reviewing || !selected || !event.composedPath().includes(selected) ||
          !matchesItem(selected) || !matchesPrice(selected) ||
          [...document.querySelectorAll(listings)].some(visible)) return close();
      reviewing = true;
      scrolled = false;
      mark(null);
      status.textContent = "Checking listings…";
    }, options);
    document.addEventListener("input", event => { if (event.isTrusted) close(); }, options);
    for (const type of ["pagehide", "hashchange", "popstate"]) {
      window.addEventListener(type, close, options);
    }
    observer.observe(document.documentElement, {
      childList: true, characterData: true, subtree: true, attributes: true,
      attributeFilter: ["src", "class", "style", "hidden", "inert", "disabled", "aria-disabled", "aria-hidden",
        "placeholder", "aria-label", "readonly", "type", "data-item-kind",
        "data-item-id", "data-limited-id", "data-item-type", "data-limited-type",
        "data-listing-id", "data-option-id", "value"]
    });
    update();
  }
})();
