// Общие помощники JS-тестов: загрузка наших скриптов в jsdom (как в браузере, без сети).
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { JSDOM } from "jsdom";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..", "..");

export function loadPage(html, scripts, { beforeScripts } = {}) {
  const dom = new JSDOM(`<!DOCTYPE html><html><head></head><body>${html}</body></html>`, {
    runScripts: "outside-only",
    url: "http://localhost:8000/panel/",
    pretendToBeVisual: true,
  });
  const { window } = dom;
  if (beforeScripts) beforeScripts(window);
  for (const name of scripts) {
    window.eval(readFileSync(join(ROOT, "static", "js", name), "utf8"));
  }
  return window;
}

// jsdom не реализует showModal/close у <dialog> — минимальная замена с событием close, как в браузере
export function polyfillDialog(window) {
  const proto = window.HTMLDialogElement.prototype;
  proto.showModal = function () { this.open = true; };
  proto.close = function (value) {
    if (value !== undefined) this.returnValue = value;
    this.open = false;
    this.dispatchEvent(new window.Event("close"));
  };
}

export function submit(window, form) {
  const event = new window.Event("submit", { bubbles: true, cancelable: true });
  form.dispatchEvent(event);
  return event;
}
