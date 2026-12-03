// Light or dark (3 Dec 2026): the sun / moon switch in the top bar. Dark is SGXray's default; the choice is
// remembered in this browser only (localStorage, never sent to SGXray). base.html applies a saved "light" before
// the page draws, so there's no flash of the wrong colours; this script only runs the switch.
// The home page stays dark (its 3D scene is built for night), so it has no switch.
(function () {
  const KEY = "sgxray-theme";
  const btn = document.querySelector("[data-theme-switch]");
  if (!btn) return;
  const root = document.documentElement;
  const show = light => {
    btn.setAttribute("aria-pressed", String(light));
    btn.setAttribute("aria-label", light ? "Switch to dark mode" : "Switch to light mode");
    btn.title = light ? "Dark mode" : "Light mode";
  };
  show(root.dataset.theme === "light");
  btn.hidden = false;
  btn.addEventListener("click", () => {
    const light = root.dataset.theme !== "light";
    root.classList.add("theme-changing");               // no colour fades while everything changes at once
    if (light) root.dataset.theme = "light"; else delete root.dataset.theme;
    show(light);
    try { localStorage.setItem(KEY, light ? "light" : "dark"); } catch (e) { /* private mode: just not remembered */ }
    requestAnimationFrame(() => requestAnimationFrame(() => root.classList.remove("theme-changing")));
  });
})();
