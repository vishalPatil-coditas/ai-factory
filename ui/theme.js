/* Page theme (light | dark). Loaded in <head> so the theme is set before the first paint (no light flash).
   Order: the saved choice, else the system preference. The header button toggles it; other code listens for
   the "factory-theme" event on window (the Workflow card follows it). */
"use strict";
(function () {
  const KEY = "factory.theme";
  const root = document.documentElement;

  function saved() {
    try {
      const v = localStorage.getItem(KEY);
      return v === "dark" || v === "light" ? v : null;
    } catch (err) { return null; }
  }
  function system() {
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  function get() { return root.getAttribute("data-theme") === "dark" ? "dark" : "light"; }

  function syncButton() {
    const btn = document.getElementById("theme-toggle");
    if (!btn) return;
    const dark = get() === "dark";
    btn.setAttribute("aria-pressed", String(dark));
    const label = dark ? "Switch to light theme" : "Switch to dark theme";
    btn.setAttribute("aria-label", label);
    btn.title = label;
  }

  function apply(theme) {
    root.setAttribute("data-theme", theme);
    syncButton();
    window.dispatchEvent(new CustomEvent("factory-theme", { detail: theme }));
  }

  function set(theme) {
    try { localStorage.setItem(KEY, theme); } catch (err) { /* private mode */ }
    apply(theme);
  }

  root.setAttribute("data-theme", saved() || system());

  // Follow the system setting until the user picks a theme here.
  if (window.matchMedia) {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = () => { if (!saved()) apply(system()); };
    if (mq.addEventListener) mq.addEventListener("change", onChange);
  }

  document.addEventListener("DOMContentLoaded", () => {
    const btn = document.getElementById("theme-toggle");
    if (btn) btn.addEventListener("click", () => set(get() === "dark" ? "light" : "dark"));
    syncButton();
  });

  window.FactoryTheme = { get, set };
})();
