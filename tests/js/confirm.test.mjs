// Подтверждение опасных действий: на сайте — window.confirm (confirm.js), в панели — окно <dialog> с
// обязательной причиной (panel.js). Без подтверждения форма не отправляется.
import assert from "node:assert/strict";
import { test } from "node:test";

import { loadPage, polyfillDialog, submit } from "./helpers.mjs";

const DIALOG = `
<dialog id="confirm-dialog"><form method="dialog">
  <h2 data-confirm-title>t</h2><p data-confirm-text></p>
  <div data-confirm-reason-box hidden><textarea id="confirm-reason"></textarea>
    <p class="hidden" data-confirm-reason-error>err</p></div>
  <button value="cancel">Отмена</button><button value="ok" data-confirm-ok>OK</button>
</form></dialog>`;

test("сайт: отказ в window.confirm останавливает отправку", () => {
  const w = loadPage('<form data-confirm="Отменить заказ?"><button>x</button></form>', ["confirm.js"]);
  let asked = "";
  w.confirm = (q) => { asked = q; return false; };
  const ev = submit(w, w.document.querySelector("form"));
  assert.equal(asked, "Отменить заказ?");
  assert.equal(ev.defaultPrevented, true);
});

test("сайт: согласие — форма уходит", () => {
  const w = loadPage('<form data-confirm="Точно?"></form>', ["confirm.js"]);
  w.confirm = () => true;
  assert.equal(submit(w, w.document.querySelector("form")).defaultPrevented, false);
});

test("сайт: форма без data-confirm не спрашивает", () => {
  const w = loadPage("<form></form>", ["confirm.js"]);
  w.confirm = () => { throw new Error("не должен спрашивать"); };
  assert.equal(submit(w, w.document.querySelector("form")).defaultPrevented, false);
});

function panelPage() {
  return loadPage(
    `${DIALOG}<form id="f" data-confirm="Отменить заказ?" data-confirm-reason="comment" data-confirm-danger>
       <button type="submit">Отменить</button></form>`,
    ["confirm.js", "panel.js"],
    { beforeScripts: (w) => polyfillDialog(w) },
  );
}

test("панель: открывается окно, а не window.confirm; кнопка — опасная", () => {
  const w = panelPage();
  w.confirm = () => { throw new Error("в панели — своё окно"); };
  const form = w.document.getElementById("f");
  const ev = submit(w, form);
  const dialog = w.document.getElementById("confirm-dialog");
  assert.equal(ev.defaultPrevented, true);
  assert.equal(dialog.open, true);
  assert.equal(dialog.querySelector("[data-confirm-text]").textContent, "Отменить заказ?");
  assert.equal(dialog.querySelector("[data-confirm-reason-box]").hidden, false);
  assert.ok(dialog.querySelector("[data-confirm-ok]").classList.contains("btn-danger"));
});

test("панель: без причины подтвердить нельзя", () => {
  const w = panelPage();
  submit(w, w.document.getElementById("f"));
  const ok = w.document.querySelector("[data-confirm-ok]");
  const click = new w.MouseEvent("click", { bubbles: true, cancelable: true });
  ok.dispatchEvent(click);
  assert.equal(click.defaultPrevented, true);
  assert.ok(!w.document.querySelector("[data-confirm-reason-error]").classList.contains("hidden"));
});

test("панель: с причиной — скрытое поле заполнено и форма отправляется повторно", () => {
  const w = panelPage();
  const form = w.document.getElementById("f");
  let sent = 0;
  form.requestSubmit = () => {
    const ev = submit(w, form);
    if (!ev.defaultPrevented) sent += 1;
  };
  submit(w, form);
  const dialog = w.document.getElementById("confirm-dialog");
  w.document.getElementById("confirm-reason").value = "  Клиент передумал  ";
  dialog.close("ok");
  assert.equal(form.querySelector('[name="comment"]').value, "Клиент передумал");
  assert.equal(sent, 1);
});

test("панель: «Отмена» в окне — ничего не отправляется", () => {
  const w = panelPage();
  const form = w.document.getElementById("f");
  let sent = 0;
  form.requestSubmit = () => { sent += 1; };
  submit(w, form);
  w.document.getElementById("confirm-dialog").close("cancel");
  assert.equal(sent, 0);
});
