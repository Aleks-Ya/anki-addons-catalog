// Streams the AI answer from /api/ask (Server-Sent Events). It starts by itself when the page loads: first a request
// for a cached answer (free, no human check), then, without a cached answer, the Turnstile check when the visitor
// has no pass, then the question.
(() => {
  const root = document.getElementById("ai");
  if (!root) return;
  const query = root.dataset.query;
  const siteKey = root.dataset.siteKey;
  const status = document.getElementById("ai-status");
  const answer = document.getElementById("ai-answer");
  const addons = document.getElementById("ai-addons");
  const widget = document.getElementById("ai-turnstile");
  const stop = document.getElementById("ai-stop");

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
  // itself, so a wrong secret on the server would ask siteverify in a loop; the visitor reloads the page instead.
  function humanCheck() {
    setStatus("Starting…");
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
          "before-interactive-callback": () => setStatus("Please confirm you are human to get the AI answer.", false),
          "after-interactive-callback": () => setStatus("Starting…"),
          callback: async (token) => {
            // At once: a token is valid for 5 minutes and only once, the pass for longer.
            const ok = await fetch("/api/verify", {
              method: "POST",
              body: new URLSearchParams({ token }),
              credentials: "same-origin",
            }).then((response) => response.ok, () => false);
            window.turnstile.remove(id);
            resolve(ok ? null : "The check failed. Please reload the page to try again.");
          },
          "error-callback": (code) => {
            window.turnstile.remove(id);
            resolve(`The human check failed (error ${code}). Please reload the page to try again.`);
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

  // One human check per page: if the server still asks for one after a pass, the cookie did not stick (blocked
  // cookies), and checking again would loop.
  let checked = false;

  async function checkThenStart() {
    if (!siteKey) {
      showError("AI search is not available right now.");
      return;
    }
    if (checked) {
      showError("The human check did not work. Please allow cookies for this site and reload the page.");
      return;
    }
    checked = true;
    const error = await humanCheck();
    if (error) showError(error);
    else start();
  }

  function start(cachedOnly = false) {
    setStatus(cachedOnly ? "" : "Starting…");
    answer.replaceChildren();
    addons.replaceChildren();
    let streamed = "";
    const filters = root.dataset.filters ? "&" + root.dataset.filters : "";
    const cached = cachedOnly ? "&cached=1" : "";
    const source = new EventSource("/api/ask?q=" + encodeURIComponent(query) + filters + cached);
    const finish = () => {
      source.close();
      stop.hidden = true;
    };
    const data = (event) => JSON.parse(event.data);

    // Closing the stream drops the connection, so the server stops the model call. The text so far stays.
    stop.hidden = cachedOnly;  // the free cached request is quick
    stop.onclick = () => {
      finish();
      setStatus("Stopped.", false);
    };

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
      if (siteKey && !data(e).pass) checkThenStart();
      else start();
    });
    source.addEventListener("error", (e) => {
      finish();
      if (cachedOnly && !e.data && !answer.innerHTML) start();  // the free request failed: ask anyway
      else if (e.data) showError(data(e));
      else if (!answer.innerHTML) showError("The connection was interrupted. Please reload the page to try again.");
    });
    source.addEventListener("verify", () => {  // no pass: the request for a cached answer failed, or the pass expired
      finish();
      checkThenStart();
    });
  }

  start(true);
})();
