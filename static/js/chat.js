// Окно чата: сообщения по WebSocket (/ws/chat/<id>/), без WebSocket — обычная отправка формы.
// HTML сообщения рендерит сервер (тот же шаблон, что при загрузке страницы, текст экранирован).
(function () {
  "use strict";
  var root = document.getElementById("chat");
  if (!root) return;
  window.OYA_CHAT_OPEN = true;

  var log = document.getElementById("chat-log");
  var form = document.getElementById("chat-form");
  var input = form.querySelector("textarea[name=text]");
  var errorBox = document.getElementById("chat-error");
  var status = document.getElementById("chat-status");
  var proto = location.protocol === "https:" ? "wss" : "ws";
  var url = proto + "://" + location.host + "/ws/chat/" + root.dataset.conversation + "/";
  var ws = null;
  var seen = {};
  Array.prototype.forEach.call(log.querySelectorAll("[data-message-id]"), function (el) {
    seen[el.dataset.messageId] = true;
  });

  function scrollDown() { log.scrollTop = log.scrollHeight; }
  function setStatus(online) { if (status) status.hidden = online; }

  function clearContext() {
    // товар/заказ прикрепляется только к первому сообщению
    Array.prototype.forEach.call(form.querySelectorAll("input[name=listing], input[name=order]"), function (el) {
      el.value = "";
    });
    var chip = document.getElementById("chat-context");
    if (chip) chip.remove();
  }

  function connect(delay) {
    ws = new WebSocket(url);
    ws.onopen = function () { delay = 1000; setStatus(true); };
    ws.onmessage = function (event) {
      var data;
      try { data = JSON.parse(event.data); } catch (e) { return; }
      if (data.type === "message" && !seen[data.id]) {
        seen[data.id] = true;
        var empty = document.getElementById("chat-empty");
        if (empty) empty.remove();
        log.insertAdjacentHTML("beforeend", data.html);
        scrollDown();
      } else if (data.type === "error") {
        errorBox.textContent = data.message;
        errorBox.hidden = false;
      }
    };
    ws.onclose = function (event) {
      setStatus(false);
      if (event.code === 4401 || event.code === 4403) return;
      var next = Math.min((delay || 1000) * 2, 30000);
      setTimeout(function () { connect(next); }, delay || 1000);
    };
  }

  form.addEventListener("submit", function (event) {
    var text = input.value.trim();
    if (!text) { event.preventDefault(); return; }
    if (!ws || ws.readyState !== WebSocket.OPEN) return; // без WebSocket — обычная отправка формы
    event.preventDefault();
    errorBox.hidden = true;
    ws.send(JSON.stringify({
      type: "message",
      text: text,
      listing: (form.querySelector("input[name=listing]") || {}).value || null,
      order: (form.querySelector("input[name=order]") || {}).value || null
    }));
    input.value = "";
    clearContext();
    input.focus();
  });

  // Enter — отправить, Shift+Enter — новая строка (на телефоне — кнопкой)
  input.addEventListener("keydown", function (event) {
    if (event.key === "Enter" && !event.shiftKey && window.matchMedia("(min-width: 640px)").matches) {
      event.preventDefault();
      form.requestSubmit();
    }
  });

  scrollDown();
  if ("WebSocket" in window) connect(1000);
})();
