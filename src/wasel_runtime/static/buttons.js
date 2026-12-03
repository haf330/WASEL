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
  // Case page cleanup (owner, 2026-12-03): type your name once. It is kept on this browser
  // and filled into every "Your name" box; one staff action is open at a time.
  const KEY = "wasel-staff-name";
  let ready = false; // an action open from the start (Send as staff) takes no focus
  window.addEventListener("load", () => { window.setTimeout(() => { ready = true; }, 0); });
  const fill = () => {
    let name = "";
    try { name = window.localStorage.getItem(KEY) || ""; } catch (e) { return; }
    if (!name) return;
    document.querySelectorAll("input[name='actor']").forEach((field) => {
      if (!field.value) field.value = name;
    });
  };
  document.addEventListener("submit", (event) => {
    const field = event.target.querySelector && event.target.querySelector("input[name='actor']");
    if (!field || !field.value.trim()) return;
    try { window.localStorage.setItem(KEY, field.value.trim()); } catch (e) { /* private mode */ }
  }, true);
  document.addEventListener("toggle", (event) => {
    const opened = event.target;
    if (!(opened instanceof HTMLDetailsElement) || !opened.open) return;
    if (!opened.classList.contains("act")) return;
    document.querySelectorAll("details.act[open]").forEach((other) => {
      if (other !== opened) other.open = false;
    });
    fill();
    const first = opened.querySelector("textarea, select, input:not([type=hidden])");
    if (first && !first.value && ready) first.focus();
  }, true);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", fill);
  else fill();
  // Coming back with the page cached (browser back), put the words back.
  window.addEventListener("pageshow", () => {
    document.querySelectorAll("button[aria-busy='true']").forEach((button) => {
      button.removeAttribute("aria-busy");
      if (button.dataset.label) button.textContent = button.dataset.label;
    });
  });
})();
