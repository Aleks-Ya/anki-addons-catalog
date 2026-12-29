// Search box: the question field grows with the text (it scrolls only above its max height), Enter asks and
// Shift+Enter starts a new line.
(() => {
  const form = document.querySelector("form.searchbox");
  if (!form) return;
  const box = form.elements.q;

  const fit = () => {
    box.style.height = "auto";
    const height = box.scrollHeight + box.offsetHeight - box.clientHeight;
    box.style.height = height + "px";
    // Scroll only when the text is taller than the max-height: below it the field grows, and a pixel of rounding
    // would make Firefox on Android flash its scroll bar at each key.
    box.style.overflowY = box.offsetHeight < height ? "auto" : "hidden";
  };
  box.addEventListener("input", fit);
  window.addEventListener("resize", fit);
  fit();

  box.addEventListener("keydown", (e) => {
    // Enter also confirms Japanese, Chinese and Korean input methods: do not submit then.
    if (e.defaultPrevented) return;  // find_addon.js opens the chosen suggestion
    if (e.key !== "Enter" || e.shiftKey || e.isComposing) return;
    e.preventDefault();
    form.requestSubmit();
  });
})();
