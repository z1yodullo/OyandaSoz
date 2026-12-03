// Счётчики панели (обновление без перезагрузки) и переключатель темы.
import assert from "node:assert/strict";
import { test } from "node:test";

import { loadPage } from "./helpers.mjs";

test("счётчики: событие oya:counters → запрос JSON → бейджи и цифры обновлены", async () => {
  const w = loadPage(
    `<span data-counter="orders" hidden></span><span data-counter="chats">3</span>
     <span data-counter-value="orders">0</span>`,
    ["panel.js"],
    {
      beforeScripts: (win) => {
        win.document.body.dataset.countersUrl = "/panel/counters/";
        win.fetch = async (url) => {
          assert.equal(url, "/panel/counters/");
          return { ok: true, json: async () => ({ orders: 5, chats: 0 }) };
        };
      },
    },
  );
  w.document.dispatchEvent(new w.CustomEvent("oya:counters"));
  await new Promise((r) => setTimeout(r, 500)); // в panel.js — пауза 400 мс (пачка событий → один запрос)
  const [orders, chats] = w.document.querySelectorAll("[data-counter]");
  assert.equal(orders.textContent, "5");
  assert.equal(orders.hidden, false);
  assert.equal(chats.hidden, true); // 0 — бейдж скрыт
  assert.equal(w.document.querySelector("[data-counter-value]").textContent, "5");
});

function themePage({ prefersDark = false } = {}) {
  const posts = [];
  const w = loadPage(
    `<meta id="theme-color"><button data-theme-toggle data-theme-url="/theme/" data-csrf="tok"
       data-label-light="Тема: светлая" data-label-dark="Тема: тёмная" data-label-auto="Тема: как в системе"></button>`,
    ["theme.js"],
    {
      beforeScripts: (win) => {
        win.matchMedia = () => ({ matches: prefersDark, addEventListener() {} });
        win.fetch = (url, opts) => { posts.push({ url, opts }); return Promise.resolve({ ok: true }); };
      },
    },
  );
  return { w, posts };
}

test("тема: auto → light → dark → auto, класс .dark, localStorage и сохранение в профиль", () => {
  const { w, posts } = themePage();
  const html = w.document.documentElement;
  const btn = w.document.querySelector("[data-theme-toggle]");
  assert.equal(html.getAttribute("data-theme-pref"), "auto");

  btn.click();
  assert.equal(html.getAttribute("data-theme-pref"), "light");
  assert.equal(html.classList.contains("dark"), false);
  assert.equal(w.localStorage.getItem("theme"), "light");
  assert.equal(btn.getAttribute("aria-label"), "Тема: светлая");

  btn.click();
  assert.equal(html.classList.contains("dark"), true);
  assert.equal(w.document.getElementById("theme-color").getAttribute("content"), "#0E1116");

  btn.click();
  assert.equal(html.getAttribute("data-theme-pref"), "auto");
  assert.equal(posts.length, 3);
  assert.equal(posts[0].url, "/theme/");
  assert.equal(posts[0].opts.headers["X-CSRFToken"], "tok");
});

test("тема «как в системе» следует настройке ОС", () => {
  const { w } = themePage({ prefersDark: true });
  assert.equal(w.document.documentElement.classList.contains("dark"), true);
});
