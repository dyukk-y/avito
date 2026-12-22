import { h, fill, amount, btn, confirm, icon, iconBtn, isSale, oneOf, photo, tag, toast, wait } from "./dom.js";
import { ago, cap, day, money, num, versus, when } from "./fmt.js";
import { attempt, back, backBtn, failed, go, store, views } from "./app.js";
import * as api from "./api.js";
import { openLink, tick } from "./tg.js";

const change = (f) => (f.first && f.price && f.first !== f.price ? Math.round(((f.price - f.first) / f.first) * 100) : 0);
const stage = (key) => store.dict.stages.find((s) => s.key === key);

views.deals = () => {
  const body = h("div", null, h("div", { class: "sheet" }, wait("Открываю сделки…"))), compare = btn("Сравнить", () => {}, "slim");
  let items = [], picking = false, picked = [];
  const head = h("header", { class: "top" }, h("h1", null, "Сделки"), compare);
  compare.onclick = () => { picking = !picking; picked = []; tick(); draw(); };
  const line = (f) => h("article", { class: "deal" }, h("button", { class: "open", "aria-label": `${f.title}, ${money(f.price)}`, "aria-pressed": picking ? String(picked.includes(f)) : null, onclick: () => {
    if (!picking) { go("deal", { deal: f }); return; }
    if (!f.pk) { toast("Этого объявления уже нет в базе — сравнить не с чем"); return; }
    picked = picked.includes(f) ? picked.filter((x) => x !== f) : [...picked, f].slice(-3); draw();
  } }), picking ? h("div", { class: "pick" }, h("div", { class: "check", "aria-checked": String(picked.includes(f)) }, h("span", { class: "box" }, icon("check")))) : photo(f.img),
  h("div", null, h("b", null, f.title), h("div", { class: "row wrap" }, tag(f.price, false), change(f) < 0 && h("span", { class: "was" }, num(f.first)), change(f) !== 0 && h("span", { class: change(f) < 0 ? "good" : "bad" }, `${change(f) > 0 ? "+" : "−"}${Math.abs(change(f))}%`)),
    h("p", { class: "note small" }, f.gone ? "Снято с публикации" : [f.target && `жду ${money(f.target)}`, f.remind && `напомню ${when(f.remind)}`, `в сделках с ${day(f.added)}`].filter(Boolean).map((t, i) => (i ? t : cap(t))).join(", ")),
    f.note && h("p", { class: "small pre" }, f.note)));
  const draw = () => {
    compare.hidden = items.filter((f) => f.pk).length < 2;
    compare.textContent = picking ? "Отмена" : "Сравнить";
    if (!items.length) {
      fill(body, h("section", { class: "sheet empty" }, h("h2", null, "Сюда — то, что понравилось"), h("p", { class: "note" }, "Нажмите звезду у объявления. Бот будет следить за его ценой, скажет, если его снимут, а здесь удобно помнить, кому вы написали и с кем договорились.")));
      return;
    }
    fill(body, picking && h("section", { class: "sheet row" }, h("p", { class: "grow note" }, "Отметьте два или три объявления."), btn(`Сравнить ${picked.length || ""}`, () => go("compare", { pks: picked.map((f) => f.pk) }), "main slim", { disabled: picked.length < 2 })),
      store.dict.stages.map((s) => { const own = items.filter((f) => f.stage === s.key); return own.length > 0 && h("section", { class: "sheet flush" }, h("h2", { class: "in" }, `${s.label}, ${own.length}`), own.map(line)); }));
  };
  const load = async () => { try { items = (await api.get("deals")).items; store.deals = items.filter((f) => stage(f.stage).active && !f.gone).length; draw(); } catch (e) { fill(body, failed(e, load)); } };
  load();
  const node = h("div", null, head, body);
  node.addEventListener("back", load);
  return node;
};

views.deal = ({ deal }) => {
  let f = deal;
  const node = h("div");
  const save = async (data, note) => { const r = await attempt(() => api.patch(`deals/${f.id}`, data)); if (r) { f = r; if (note) toast(note); draw(); } return r; };
  const draw = () => {
    const active = stage(f.stage).active && !f.gone;
    let target = f.target;
    const note = h("textarea", { class: "input", maxlength: 500, placeholder: "О чём договорились, телефон, адрес", value: f.note, onchange: () => { if (note.value.trim() !== f.note) save({ note: note.value }, "Заметка сохранена"); } });
    fill(node, h("header", { class: "top" }, backBtn(), h("h1", null, "Сделка"), iconBtn("trash", "Убрать из сделок", () => confirm("Убрать из сделок?", "Бот перестанет следить за ценой этого объявления, заметка сотрётся.", "Убрать", async () => {
      if (await attempt(() => api.del(`deals/${f.id}`))) { store.deals--; toast("Убрал из сделок"); back(); }
    }))),
    h("section", { class: "sheet flush" }, h("article", { class: "deal" }, photo(f.img), h("div", null, h("b", null, f.title), h("div", { class: "row wrap" }, tag(f.price, false, "mid"), change(f) < 0 && h("span", { class: "was" }, num(f.first))),
      h("p", { class: "note small" }, f.gone ? "Снято с публикации" : `Цену проверил ${ago(f.checked)}`))),
    h("div", { class: "row wrap in" }, f.pk && btn("Разбор и сообщение", () => go("item", { pk: f.pk }), "slim main"), btn("Открыть на сайте", () => openLink(f.url), "slim"))),
    h("section", { class: "sheet" }, h("h2", null, "На каком этапе"), oneOf(store.dict.stages.map((s) => ({ key: s.key, label: s.label })), f.stage, (v) => save({ stage: v }), "Этап")),
    active && h("section", { class: "sheet" }, h("h2", null, "Ждать цену"), h("p", { class: "note" }, f.target ? `Напишу, когда опустится до ${money(f.target)}.` : "Напишу в чат, как только продавец уступит."),
      h("div", { class: "row gap" }, h("div", { class: "grow" }, amount(f.target, (v) => { target = v; }, f.price ? `Меньше ${money(f.price)}` : "Цена", "Желаемая цена")), btn("Ждать", () => save({ target }, target ? "Буду ждать эту цену" : "Больше не жду")))),
    active && h("section", { class: "sheet" }, h("h2", null, "Напомнить"), f.remind ? h("div", { class: "row wrap" }, h("p", { class: "grow" }, `Напишу ${when(f.remind)}`), btn("Не напоминать", () => save({ remind: null }, "Напоминание убрал"), "slim"))
      : h("div", { class: "chips" }, store.dict.reminders.map((r) => h("button", { class: "chip", onclick: () => save({ remind: r.key }, "Напомню в чате") }, cap(r.label))))),
    h("section", { class: "sheet" }, h("h2", null, "Заметка"), note));
  };
  draw();
  return node;
};

views.compare = ({ pks }) => {
  const box = h("section", { class: "sheet" }, wait("Сравниваю…")), node = h("div", null, h("header", { class: "top" }, backBtn(), h("h1", null, "Сравнение")), box);
  Promise.all(pks.map((pk) => api.get(`items/${pk}`))).then((list) => {
    const best = Math.max(...list.map((d) => d.score?.value || 0)), low = Math.min(...list.map((d) => d.price || Infinity));
    const line = (name, f) => { const cells = list.map(f); return cells.some((c) => c) && [name && h("tr", null, h("th", { colspan: list.length }, name)), h("tr", null, cells.map((c) => h("td", null, c || h("span", { class: "note" }, "не указано"))))]; };
    const keys = [...new Set(list.flatMap((d) => Object.keys(d.params || {})))].filter((k) => new Set(list.map((d) => d.params[k])).size > 1).slice(0, 14);
    fill(box, h("table", { class: "compare" }, h("tbody", null,
      line("", (d) => h("button", { class: "link", onclick: () => go("item", { pk: d.pk }) }, d.title)),
      line("Цена", (d) => [tag(d.price, isSale({ diff: d.market?.similar ? d.market.diff : null })), d.price === low && h("p", { class: "good small" }, "Дешевле всех")]),
      line("Против похожих", (d) => d.market?.diff !== null && d.market && versus(d.market.diff)),
      line("Оценка", (d) => d.score && [h("b", null, `${d.score.value} из 100`), d.score.value === best && h("p", { class: "good small" }, "Лучшая")]),
      line("Плюсы", (d) => d.score?.plus.join(", ")), line("Минусы", (d) => d.score?.minus.join(", ")),
      line("Осторожно", (d) => d.flags.length > 0 && h("span", { class: "bad" }, d.flags.join("; "))), line("Не написано", (d) => d.missing.join(", ")),
      line("Продавец", (d) => [d.seller.type, d.seller.rating && `рейтинг ${d.seller.rating}`].filter(Boolean).join(", ")), line("Где", (d) => d.place),
      line("Начать торг с", (d) => d.bargain && money(d.bargain.offer)), keys.map((k) => line(k, (d) => d.params[k])))));
  }, (e) => fill(box, h("p", { class: "bad" }, e.message)));
  return node;
};
