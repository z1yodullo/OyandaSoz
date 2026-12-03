/*
 * Переключатель темы (кнопка data-theme-toggle в шапке).
 * Режимы: auto → light → dark → auto. Класс .dark на <html> и иконку меняем сразу, без перезагрузки.
 * Выбор хранится в localStorage («theme», как у админки Django); вошедшему пользователю — ещё и в профиле.
 */
(function () {
  "use strict";
  var root = document.documentElement;
  var media = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  var ORDER = ["auto", "light", "dark"];

  function current() {
    var pref = root.getAttribute("data-theme-pref");
    return ORDER.indexOf(pref) >= 0 ? pref : "auto";
  }

  function apply(pref) {
    var dark = pref === "dark" || (pref === "auto" && !!media && media.matches);
    root.classList.toggle("dark", dark);
    root.setAttribute("data-theme-pref", pref);
    var meta = document.getElementById("theme-color");
    if (meta) meta.setAttribute("content", dark ? "#0E1116" : "#FAFAF7");
    document.querySelectorAll("[data-theme-toggle]").forEach(function (btn) {
      var label = btn.getAttribute("data-label-" + pref);
      if (label) { btn.setAttribute("title", label); btn.setAttribute("aria-label", label); }
    });
  }

  function save(pref, btn) {
    try { localStorage.setItem("theme", pref); } catch (e) {}
    var url = btn && btn.getAttribute("data-theme-url");
    if (!url || !window.fetch) return;
    var body = new URLSearchParams();
    body.set("theme", pref);
    fetch(url, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      headers: { "X-CSRFToken": btn.getAttribute("data-csrf") || "" },
    }).catch(function () { /* не сохранилось в профиле — останется на этом устройстве */ });
  }

  document.addEventListener("click", function (event) {
    var btn = event.target.closest("[data-theme-toggle]");
    if (!btn) return;
    var next = ORDER[(ORDER.indexOf(current()) + 1) % ORDER.length];
    apply(next);
    save(next, btn);
  });

  // «Как в системе»: следим за сменой темы ОС на лету
  if (media) {
    var onChange = function () { if (current() === "auto") apply("auto"); };
    if (media.addEventListener) media.addEventListener("change", onChange);
    else if (media.addListener) media.addListener(onChange);
  }

  apply(current());
})();
