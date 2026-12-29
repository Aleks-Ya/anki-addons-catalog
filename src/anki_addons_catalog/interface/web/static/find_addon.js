// Suggests addons by a part of their id or by title words, as a list of links below the field (an ARIA combobox), in:
// - the question field: Enter without a chosen suggestion submits the form to /search, which opens an addon by id or
//   AnkiWeb link, or else asks the AI;
// - the "Addon ID or title" field of the Browse page: Enter without a chosen suggestion submits the form to /find,
//   which opens an addon by id, AnkiWeb link or exact title, or else lists the addons with those words.
// Loaded before searchbox.js, so that Enter opens a chosen suggestion instead of asking.
(() => {
const suggestAddons = (input, none) => {  // none: the note that nothing matches, if the field has one
  const form = input.form;
  const list = document.getElementById(input.getAttribute("aria-controls"));
  const multiline = input.tagName === "TEXTAREA";
  const MAX_CHARS = 100;  // MAX_KEYWORD_CHARS in domain/models.py: /api/suggest ignores the rest of the text
  const MIN_TITLE_CHARS = 2;  // as in application/catalog.py: shorter words get no suggestions, on purpose
  const cache = new Map();  // typed text -> suggestions
  let timer = 0;
  let latest = "";  // the text of the newest request: an older, slower answer is dropped
  let active = -1;  // index of the option chosen with the arrow keys

  const options = () => [...list.children];

  // While a search runs, app.css shows a spinner in the "Addon ID or title" field.
  const setBusy = (busy) => {
    if (busy) input.setAttribute("aria-busy", "true");
    else input.removeAttribute("aria-busy");
  };

  const setActive = (index) => {
    const all = options();
    active = index;
    all.forEach((option, i) => option.classList.toggle("active", i === index));
    if (index >= 0) {
      input.setAttribute("aria-activedescendant", all[index].id);
      all[index].scrollIntoView({ block: "nearest" });
    } else {
      input.removeAttribute("aria-activedescendant");
    }
  };

  const close = () => {
    list.hidden = true;
    if (none) none.hidden = true;
    input.setAttribute("aria-expanded", "false");
    setActive(-1);
  };

  const show = (suggestions, text) => {
    list.replaceChildren(...suggestions.map(({ id, title }, i) => {
      const option = document.createElement("li");
      option.id = list.id + "-option-" + i;
      option.setAttribute("role", "option");
      const link = document.createElement("a");
      link.href = "/addon/" + id;
      link.tabIndex = -1;
      const number = document.createElement("small");
      number.textContent = id;
      link.append(title + " ", number);
      option.append(link);
      return option;
    }));
    setActive(-1);
    if (!suggestions.length) {
      close();
      if (none) none.hidden = !(/^\d+$/.test(text) || text.length >= MIN_TITLE_CHARS);  // could it have matched?
      return;
    }
    if (none) none.hidden = true;
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
  };

  const suggest = async (text) => {
    latest = text;
    setBusy(!cache.has(text));
    if (!cache.has(text)) {
      try {
        const response = await fetch("/api/suggest?q=" + encodeURIComponent(text));
        if (!response.ok) return;  // the catalog failed: keep the list as it is, and try again later
        cache.set(text, await response.json());
      } catch {
        return;  // offline: keep the list as it is
      } finally {
        if (text === latest) setBusy(false);  // else a newer search still runs, or the form was submitted
      }
    }
    if (text === latest && document.activeElement === input) show(cache.get(text), text);
  };

  input.addEventListener("input", () => {
    clearTimeout(timer);
    const text = input.value.trim();
    if (!text || (multiline && text.length > MAX_CHARS)) { latest = ""; setBusy(false); close(); return; }
    timer = setTimeout(() => suggest(text), 150);
  });

  input.addEventListener("keydown", (e) => {
    const count = options().length;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (!count || (multiline && list.hidden)) return;  // the arrows move the cursor between the lines
      e.preventDefault();
      if (list.hidden) { list.hidden = false; input.setAttribute("aria-expanded", "true"); }
      const step = e.key === "ArrowDown" ? 1 : -1;
      // Positions 0..count, where 0 is the field itself: past either end goes back to the field.
      setActive((active + 1 + step + count + 1) % (count + 1) - 1);
    } else if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !list.hidden && active >= 0) {
      e.preventDefault();
      location.href = options()[active].querySelector("a").href;
    } else if (e.key === "Escape" && !list.hidden) {
      e.preventDefault();  // a search field would also clear its text
      close();
    }
  });

  // A click on a suggestion must not blur the field first, or the list closes before the click lands.
  list.addEventListener("mousedown", (e) => e.preventDefault());
  input.addEventListener("blur", close);
  input.addEventListener("focus", () => {
    if (latest && input.value.trim() === latest && cache.has(latest)) show(cache.get(latest), latest);
  });

  form.addEventListener("submit", (e) => {
    if (!input.value.trim()) { e.preventDefault(); return; }
    clearTimeout(timer);
    latest = "";  // drop the answers still on their way
    close();
    setBusy(true);  // until the next page opens
  });
  window.addEventListener("pageshow", () => setBusy(false));  // Back may restore the page as it was when left
};

const question = document.querySelector("form.searchbox textarea");
if (question) suggestAddons(question, null);
const find = document.getElementById("f-find");
if (find) suggestAddons(find, document.getElementById("f-find-none"));
})();
