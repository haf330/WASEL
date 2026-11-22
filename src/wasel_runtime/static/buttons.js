// WASEL operations pages: buttons that respond (design refresh D4, owner 2026-11-22).
// After a click that sends a form, the button shows "Sending…" and cannot be pressed twice;
// the page that comes back shows the result. Every page works without this script.
(() => {
  "use strict";
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || form.method.toLowerCase() !== "post") return;
    const button = event.submitter || form.querySelector("button[type=submit], button");
    if (!button || button.getAttribute("aria-busy") === "true") {
      if (button) event.preventDefault();
      return;
    }
    button.setAttribute("aria-busy", "true");
    button.dataset.label = button.textContent;
    button.textContent = "Sending…";
  });
  // Coming back with the page cached (browser back), put the words back.
  window.addEventListener("pageshow", () => {
    document.querySelectorAll("button[aria-busy='true']").forEach((button) => {
      button.removeAttribute("aria-busy");
      if (button.dataset.label) button.textContent = button.dataset.label;
    });
  });
})();
