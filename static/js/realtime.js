// Уведомления в реальном времени (WebSocket /ws/notifications/).
// Обновляет значок колокольчика, отмечает новые сообщения чата и показывает всплывашку.
// При обрыве связи переподключается с нарастающей паузой (1 → 30 с).
(function () {
  "use strict";
  var proto = location.protocol === "https:" ? "wss" : "ws";
  var toastTimer = null;

  function setBadge(id, value) {
    var el = document.getElementById(id);
    if (!el) return;
    el.textContent = value ? String(value) : "";
    el.hidden = !value;
  }

  function toast(data) {
    var box = document.getElementById("toast");
    if (!box) return;
    document.getElementById("toast-title").textContent = data.title || "";
    document.getElementById("toast-text").textContent = data.text || "";
    var link = document.getElementById("toast-link");
    if (data.url) link.setAttribute("href", data.url); else link.removeAttribute("href");
    box.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { box.classList.add("hidden"); }, 6000);
  }

  function connect(delay) {
    var ws = new WebSocket(proto + "://" + location.host + "/ws/notifications/");
    ws.onopen = function () { delay = 1000; };
    ws.onmessage = function (event) {
      var data;
      try { data = JSON.parse(event.data); } catch (e) { return; }
      if (data.type === "counters") {
        // счётчики панели изменились — панель сама перезапросит числа (static/js/panel.js)
        document.dispatchEvent(new CustomEvent("oya:counters"));
        return;
      }
      if (data.type !== "notification") return;
      setBadge("notif-badge", data.unread);
      if (data.kind === "chat") {
        // в открытом чате сообщение и так видно — всплывашка не нужна
        if (window.OYA_CHAT_OPEN) return;
        var chat = document.getElementById("chat-badge");
        if (chat && chat.hidden) setBadge("chat-badge", "•");
      }
      toast(data);
    };
    ws.onclose = function (event) {
      if (event.code === 4401) return; // не вошёл — не переподключаемся
      var next = Math.min((delay || 1000) * 2, 30000);
      setTimeout(function () { connect(next); }, delay || 1000);
    };
  }

  if ("WebSocket" in window) connect(1000);
})();
