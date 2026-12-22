// Moves an opened info note back inside the screen when it goes past an edge (the CSS opens it under its icon).
(() => {
  const MARGIN = 8;
  for (const details of document.querySelectorAll("details.info")) {
    details.addEventListener("toggle", () => {
      const box = details.querySelector(":scope > div");
      if (!details.open || !box) return;
      box.style.translate = "";
      const rect = box.getBoundingClientRect();
      const width = document.documentElement.clientWidth;
      const shift = rect.left < MARGIN ? MARGIN - rect.left
        : rect.right > width - MARGIN ? width - MARGIN - rect.right : 0;
      if (shift) box.style.translate = `${shift}px 0`;
    });
  }
})();
