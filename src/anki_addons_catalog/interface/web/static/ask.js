// Streams the AI answer from /api/ask (Server-Sent Events). It starts by itself when the visitor has just typed the
// question in the search box, or when the answer is cached (free, no human check); otherwise after a click on the
// button, as a question that starts on every page load is mostly cancelled by a filter change or a quick exit, but
// still costs money. The human check is free, so it runs while the visitor reads the page, and the click starts the
// AI at once.
(() => {
  const root = document.getElementById("ai");
  if (!root) return;
  const query = root.dataset.query;
  const siteKey = root.dataset.siteKey;
  const status = document.getElementById("ai-status");
  const answer = document.getElementById("ai-answer");
  const addons = document.getElementById("ai-addons");
  const widget = document.getElementById("ai-turnstile");
  const button = document.getElementById("ai-start");

  const setStatus = (text, busy = true) => {
    status.replaceChildren();
    if (!text) return;
    const span = document.createElement("span");
    span.textContent = text;
    if (busy) span.setAttribute("aria-busy", "true");
    status.append(span);
  };
  const showError = (text) => {
    status.replaceChildren();
    const p = document.createElement("p");
    p.className = "error";
    p.textContent = text;
    status.append(p);
  };

  // The Turnstile check: resolves to null when the visitor got a pass (a cookie), else to an error text. Most visitors
  // never see the widget. A rejected token is not retried with a widget reset: in Managed mode a reset can pass by
  // itself, so a wrong secret on the server would ask siteverify in a loop; the callers show the button again instead.
  function humanCheck() {
    return new Promise((resolve) => {
      const render = () => {
        if (!window.turnstile) {  // the script was blocked or failed to load
          resolve("The human check could not load. Please reload the page.");
          return;
        }
        const id = window.turnstile.render(widget, {
          sitekey: siteKey,
          action: "ask",  // the server accepts only tokens for this action
          appearance: "interaction-only",
          "before-interactive-callback": () => setStatus("Please confirm you are human to use the AI search.", false),
          "after-interactive-callback": () => setStatus(button.hidden ? "Starting…" : ""),
          callback: async (token) => {
            // At once: a token is valid for 5 minutes and only once, the pass for longer.
            const ok = await fetch("/api/verify", {
              method: "POST",
              body: new URLSearchParams({ token }),
              credentials: "same-origin",
            }).then((response) => response.ok, () => false);
            window.turnstile.remove(id);
            resolve(ok ? null : "The check failed. Please try again.");
          },
          "error-callback": (code) => {
            window.turnstile.remove(id);
            resolve(`The human check failed (error ${code}). Please try again later.`);
            return true;  // handled: Turnstile does not log a warning
          },
          "expired-callback": () => window.turnstile.reset(id),
          "timeout-callback": () => window.turnstile.reset(id),
        });
      };
      if (window.turnstile || document.readyState === "complete") render();
      else window.addEventListener("load", render, { once: true });
    });
  }

  // The human check that runs in the background while the visitor reads the page, before a click on the button.
  let check = null;

  function start(cachedOnly = false) {
    setStatus(cachedOnly ? "" : "Starting…");
    answer.replaceChildren();
    addons.replaceChildren();
    let streamed = "";
    const filters = root.dataset.filters ? "&" + root.dataset.filters : "";
    const cached = cachedOnly ? "&cached=1" : "";
    const source = new EventSource("/api/ask?q=" + encodeURIComponent(query) + filters + cached);
    const finish = () => source.close();
    const data = (event) => JSON.parse(event.data);

    source.addEventListener("status", (e) => setStatus(data(e) + "…"));
    source.addEventListener("text", (e) => {
      streamed += data(e);
      answer.classList.add("streaming");
      answer.textContent = streamed;
    });
    source.addEventListener("answer", (e) => {
      answer.classList.remove("streaming");
      answer.innerHTML = data(e).html;  // rendered server-side from markdown with raw HTML disabled
    });
    source.addEventListener("addons", (e) => {
      const payload = data(e);
      if (!payload.count) return;
      addons.innerHTML = "<h3>Addons in this answer</h3>" + payload.html;
    });
    source.addEventListener("done", () => { setStatus(""); finish(); });
    source.addEventListener("not_cached", (e) => {
      finish();
      button.hidden = false;
      if (siteKey && !data(e).pass) check = humanCheck();  // free, so the click can start the AI at once
    });
    source.addEventListener("error", (e) => {
      finish();
      if (cachedOnly && !e.data && !answer.innerHTML) button.hidden = false;
      else if (e.data) showError(data(e));
      else if (!answer.innerHTML) showError("The connection was interrupted. Please reload the page to try again.");
    });
    source.addEventListener("verify", async () => {  // a typed question, or the pass expired while the page was open
      finish();
      if (!siteKey) {
        showError("AI search is not available right now.");
        return;
      }
      const error = await humanCheck();
      if (!error) start();
      else {
        showError(error);
        button.hidden = false;
      }
    });
  }

  button.addEventListener("click", async () => {
    button.hidden = true;
    if (check) {
      if (!status.textContent) setStatus("Starting…");  // keeps the request to confirm, if the widget shows
      const error = await check;
      check = null;  // after a failure, the next click checks again through the verify event
      if (error) {
        showError(error);
        button.hidden = false;
        return;
      }
    }
    start();
  });

  const typed = (() => {
    try {
      const value = sessionStorage.getItem("ai-ask");
      sessionStorage.removeItem("ai-ask");  // once: a reload or a filter change is not typing
      return value;
    } catch {
      return null;
    }
  })();
  const normalize = (text) => (text || "").replace(/\s+/g, " ").trim();
  button.hidden = true;
  if (typed !== null && normalize(typed) === normalize(query)) start();
  else start(true);
})();
