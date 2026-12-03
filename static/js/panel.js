/*
 * Панель управления:
 *  1) окно подтверждения опасных действий (<dialog id="confirm-dialog">) для форм с data-confirm,
 *     с обязательной причиной (data-confirm-reason="имя_поля");
 *  2) счётчики меню и карточек дашборда — обновляются без перезагрузки по событию "oya:counters"
 *     (его шлёт realtime.js, когда сервер сообщил по WebSocket, что что-то изменилось).
 * Без inline-скриптов (строгий CSP).
 */
(function () {
  "use strict";

  // --- 1. Подтверждение -------------------------------------------------------------------------
  var dialog = document.getElementById("confirm-dialog");
  var pending = null; // {form, submitter}

  function q(sel) { return dialog.querySelector(sel); }

  if (dialog && typeof dialog.showModal === "function") {
    document.addEventListener("submit", function (event) {
      var form = event.target;
      if (!form.matches || !form.matches("form[data-confirm]")) return;
      if (form.dataset.confirmed === "1") { form.dataset.confirmed = ""; return; }
      event.preventDefault();
      event.stopImmediatePropagation();
      pending = { form: form, submitter: event.submitter || null };
      q("[data-confirm-title]").textContent = form.dataset.confirmTitle || dialog.dataset.defaultTitle || q("[data-confirm-title]").textContent;
      q("[data-confirm-text]").textContent = form.dataset.confirm;
      var ok = q("[data-confirm-ok]");
      ok.textContent = form.dataset.confirmButton || ok.dataset.defaultText || ok.textContent;
      if (!ok.dataset.defaultText) ok.dataset.defaultText = ok.textContent;
      ok.classList.toggle("btn-danger", form.hasAttribute("data-confirm-danger"));
      ok.classList.toggle("btn-primary", !form.hasAttribute("data-confirm-danger"));
      var needReason = !!form.dataset.confirmReason;
      q("[data-confirm-reason-box]").hidden = !needReason;
      q("[data-confirm-reason-error]").classList.add("hidden");
      q("#confirm-reason").value = "";
      dialog.showModal();
      if (needReason) q("#confirm-reason").focus();
    }, true);

    q("[data-confirm-ok]").addEventListener("click", function (event) {
      if (!pending || !pending.form.dataset.confirmReason) return;
      if (!q("#confirm-reason").value.trim()) {
        event.preventDefault();
        q("[data-confirm-reason-error]").classList.remove("hidden");
        q("#confirm-reason").focus();
      }
    });

    dialog.addEventListener("close", function () {
      if (!pending) return;
      var form = pending.form, submitter = pending.submitter;
      pending = null;
      if (dialog.returnValue !== "ok") return;
      var field = form.dataset.confirmReason;
      if (field) {
        var input = form.querySelector('[name="' + field + '"]');
        if (!input) {
          input = document.createElement("input");
          input.type = "hidden";
          input.name = field;
          form.appendChild(input);
        }
        input.value = q("#confirm-reason").value.trim();
      }
      form.dataset.confirmed = "1";
      if (form.requestSubmit) form.requestSubmit(submitter || undefined); else form.submit();
    });
  }

  // --- 2. Счётчики --------------------------------------------------------------------------------
  var url = document.body.dataset.countersUrl;
  var timer = null;

  function apply(data) {
    document.querySelectorAll("[data-counter]").forEach(function (el) {
      var n = data[el.dataset.counter] || 0;
      el.textContent = n ? String(n) : "";
      el.hidden = !n;
    });
    document.querySelectorAll("[data-counter-value]").forEach(function (el) {
      var key = el.dataset.counterValue;
      if (key in data) el.textContent = String(data[key]);
    });
  }

  function refresh() {
    if (!url || !window.fetch) return;
    fetch(url, { credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) { if (data) apply(data); })
      .catch(function () {});
  }

  // несколько событий подряд (пачка изменений) — один запрос
  document.addEventListener("oya:counters", function () {
    clearTimeout(timer);
    timer = setTimeout(refresh, 400);
  });
})();
