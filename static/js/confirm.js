/*
 * Подтверждение опасных действий без inline-обработчиков (их запрещает Content-Security-Policy):
 * <form data-confirm="Отменить заказ?"> — перед отправкой спрашиваем пользователя.
 */
(function () {
  document.addEventListener("submit", function (event) {
    // в панели управления спрашивает своё окно (static/js/panel.js)
    var dialog = document.getElementById("confirm-dialog");
    if (dialog && typeof dialog.showModal === "function") return;
    var form = event.target.closest ? event.target.closest("form[data-confirm]") : null;
    if (form && !window.confirm(form.getAttribute("data-confirm"))) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }, true);
})();
