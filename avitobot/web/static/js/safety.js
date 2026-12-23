// «Не обманывают ли?» — проверка сообщения или ссылки продавца.
import { h, fill, btn, busy } from "./dom.js";
import { attempt } from "./app.js";
import * as api from "./api.js";

export function safety() {
  const text = h("textarea", { class: "input", maxlength: 4000, rows: 3, placeholder: "Вставьте сообщение продавца или его ссылку", "aria-label": "Сообщение продавца" }), out = h("div", { "aria-live": "polite" });
  const check = btn("Проверить", async () => {
    busy(check, true);
    const r = await attempt(() => api.post("scam", { text: text.value }));
    busy(check, false);
    if (r) fill(out, h("div", { class: `verdict ${r.level}` }, h("b", null, r.title), r.found.map((x) => h("div", null, h("p", { class: "what" }, x.what), h("p", { class: "small" }, x.tip))), h("p", { class: "small" }, r.advice)));
  }, "slim");
  return h("details", { class: "sheet part" }, h("summary", null, h("h2", null, "Не обманывают ли?"), h("span", { class: "note" }, "Проверить сообщение")),
    h("p", { class: "note" }, "Просят предоплату, код из СМС или прислали ссылку? Скажу, на что это похоже."), h("div", { class: "gap" }), text, h("div", { class: "gap" }), check, out);
}
