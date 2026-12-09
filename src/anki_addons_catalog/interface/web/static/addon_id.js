// Addon ID field of the Browse page: suggests the addons whose id starts with the typed digits, and opens the
// picked one. Enter submits the form to /addon-id, which also takes a pasted AnkiWeb link.
(() => {
  const form = document.querySelector("form.addon-id");
  if (!form) return;
  const input = form.elements.id;
  const list = document.getElementById("addon-ids");
  const cache = new Map();  // digits -> suggestions
  let timer = 0;
  let latest = "";  // the digits of the newest request: an older, slower answer is dropped

  const show = (suggestions) => {
    list.replaceChildren(...suggestions.map(({ id, title }) => {
      const option = document.createElement("option");
      option.value = String(id);
      option.label = title;
      return option;
    }));
  };

  const suggest = async (digits) => {
    latest = digits;
    if (!cache.has(digits)) {
      try {
        const response = await fetch("/api/addon-ids?prefix=" + digits);
        cache.set(digits, response.ok ? await response.json() : []);
      } catch {
        return;  // offline: keep the field as it is
      }
    }
    if (digits === latest) show(cache.get(digits));
  };

  input.addEventListener("input", (e) => {
    const value = input.value.trim();
    // Picking a suggestion fires "input" (a plain Event in Chrome, "insertReplacementText" in Firefox).
    const picked = !(e instanceof InputEvent) || e.inputType === "insertReplacementText";
    if (picked && [...list.options].some((o) => o.value === value)) {
      location.href = "/addon/" + value;
      return;
    }
    clearTimeout(timer);
    const digits = /^\d+$/.test(value) ? value : "";
    if (!digits) { latest = ""; show([]); return; }
    timer = setTimeout(() => suggest(digits), 150);
  });

  form.addEventListener("submit", (e) => {
    if (!input.value.trim()) e.preventDefault();
  });
})();
