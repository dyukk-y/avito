import { h, fill, add, btn, busy, confirm, iconBtn, menu, tag, toast, toggle, wait } from "./dom.js";
import { ago, count, every, isoDay, money, neat, num, siteName } from "./fmt.js";
import { attempt, back, backBtn, failed, go, store, tab, views } from "./app.js";
import * as api from "./api.js";
import { histogram, marketLegend, perDay, reasons, trend } from "./charts.js";
import { row } from "./feed.js";
import { openLink } from "./tg.js";

export function keep(s) {
  const i = store.searches.findIndex((x) => x.id === s.id);
  i < 0 ? store.searches.unshift(s) : (store.searches[i] = { ...store.searches[i], ...s });
  return s;
}
export const siteTag = (s) => h("span", { class: "site" }, siteName[s.site]);
function status(s) {
  if (s.error) return h("p", { class: "note small bad" }, `Не проверяется: ${s.error}`);
  if (!s.active) return h("p", { class: "note small" }, "На паузе");
  if (!s.ready) return h("p", { class: "note small" }, "Первая проверка скоро");
  return h("p", { class: "note small" }, `Проверил ${ago(s.checked)}, подходят ${num(s.passed)} из ${num(s.count)}`);
}
async function power(s, on, b) {
  const r = await attempt(() => api.patch(`searches/${s.id}`, { active: on }));
  if (!r) { b.set(!on); return; }
  Object.assign(s, { active: r.active }); keep(r);
  toast(on ? `«${s.name}» снова работает` : `«${s.name}» на паузе`);
}

views.searches = () => {
  const list = h("section", { class: "sheet flush" }), node = h("div", null, h("header", { class: "top" }, h("h1", null, "Отслеживания"),
    iconBtn("plus", "Новое отслеживание", () => tab("create"))), list);
  const draw = () => {
    fill(list, store.searches.map((s) => h("div", { class: "watch" }, h("button", { class: "open", "aria-label": `Открыть «${s.name}»`, onclick: () => go("search", { id: s.id }) }),
      h("div", null, h("b", null, s.name, " "), siteTag(s), status(s),
        s.tip && h("p", { class: "small has-tip" }, "Есть совет"),
        h("p", { class: "small" }, s.fresh > 0 && h("b", { class: "good" }, `${count(s.fresh, "новое", "новых", "новых")} за сутки`), s.fresh > 0 && s.median && ", ", s.median && `красная цена ${money(neat(s.median))}`)),
      (() => { const t = toggle("", "", s.active, (on, b) => power(s, on, b).then(draw)); t.setAttribute("aria-label", `Следить: ${s.name}`); return t; })())));
    if (!store.searches.length) add(list, h("div", { class: "empty" }, h("h2", null, "Пока ни одного"), h("p", { class: "note" }, "Напишите, что ищете, — и бот начнёт следить."), btn("Начать", () => tab("create"), "main")));
  };
  const load = async () => { try { store.searches = (await api.get("searches")).items; draw(); } catch (e) { toast(e.message); } };
  draw(); load();
  node.addEventListener("back", load);
  return node;
};

views.search = ({ id }) => {
  const node = h("div", null, h("header", { class: "top" }, backBtn(), h("h1", null, store.searches.find((s) => s.id === id)?.name || "Отслеживание")), h("div", { class: "sheet" }, wait("Считаю цены…")));
  const load = async () => {
    try { drawSearch(node, keep(await api.get(`searches/${id}`))); } catch (e) { fill(node, h("header", { class: "top" }, backBtn(), h("h1", null, "Отслеживание")), failed(e, load)); }
  };
  load();
  node.addEventListener("back", load);
  return node;
};

function drawSearch(node, s) {
  const check = btn("Проверить сейчас", async (e) => {
    const b = e.currentTarget; busy(b, true);
    const r = await attempt(() => api.post(`searches/${s.id}/check`));
    if (!r) { busy(b, false); return; }
    drawSearch(node, keep(r));
    toast(!r.result.ok ? `Не вышло: ${r.result.error}` : r.result.new ? `Нашёл ${count(r.result.new, "новое", "новых", "новых")}, прислал ${num(r.result.sent)}` : "Ничего нового");
  }, "slim");
  const title = s.about ? `${s.about}, проверяю ${every(s.interval)}` : `Проверяю ${every(s.interval)}`;
  fill(node,
    h("header", { class: "top" }, backBtn(), h("h1", null, s.name), iconBtn("dots", "Ещё", () => more(s))),
    h("section", { class: "sheet" }, h("div", null, siteTag(s), " ", h("span", { class: "note" }, title)), status(s),
      h("div", { class: "row wrap gap" }, btn("Настроить", () => go("edit", { id: s.id }), "main slim"), check, h("div", { class: "grow" }),
        (() => { const t = toggle("", "", s.active, (on, b) => power(s, on, b)); t.classList.add("fit"); t.setAttribute("aria-label", "Следить"); return h("div", null, t); })())),
    s.advice && advice(node, s),
    h("section", { class: "sheet" }, h("h2", null, "Сколько просят сейчас"), s.prices.length >= 5 ? [
      s.stats && h("div", { class: "row wrap" }, h("div", null, h("p", { class: "note small" }, "Красная цена"), tag(neat(s.stats.median), false, "mid")),
        h("p", { class: "note grow" }, `Обычно от ${money(neat(s.stats.low))} до ${money(neat(s.stats.high))}. Дешевле ${money(neat(s.stats.median * 0.88))} — уже выгодно.`)),
      h("div", { class: "gap" }), histogram(s.prices, s.stats)] : h("p", { class: "note" }, "Нужно хотя бы пять объявлений с ценой — пока их меньше.")),
    s.ready && h("section", { class: "sheet" }, h("h2", null, "Куда идёт цена"), s.days.length > 1 ? [trend(s.days), marketLegend(), table(s.days)]
      : h("p", { class: "note" }, "График появится завтра: бот запоминает по точке в день.")),
    s.count > 0 && h("section", { class: "sheet" }, h("h2", null, `Подходят ${num(s.passed)} из ${num(s.count)}`), s.reasons.length > 0 ? [h("p", { class: "note" }, "Остальные не прошли, потому что:"),
      reasons(s.reasons, s.count), h("button", { class: "link", onclick: () => go("feed", { search: s.id, tab: "skipped" }) }, "Посмотреть отсеянные")] : h("p", { class: "note" }, "Фильтры пропускают всё, что есть в выдаче.")),
    s.new_days.some(Boolean) && h("section", { class: "sheet" }, h("h2", null, "Новые за две недели"), perDay(s.new_days)),
    s.top.length > 0 && h("section", { class: "sheet flush" }, h("h2", { class: "in" }, "Лучшие сейчас"), s.top.map((c) => row(c)),
      h("div", { class: "in" }, h("button", { class: "link", onclick: () => go("feed", { search: s.id }) }, "Все объявления"))));
}
/** Совет бота: каждая поправка — кнопка с проверенным итогом. */
function advice(node, s) {
  const send = async (what, b) => {
    if (b) busy(b, true);
    const r = await attempt(() => api.post(`searches/${s.id}/advice`, { do: what }));
    if (b) busy(b, false);
    if (r) drawSearch(node, keep(r));
    return r;
  };
  return h("section", { class: "sheet advice" }, h("h2", null, s.advice.title), h("p", null, s.advice.text),
    h("div", { class: "fixes" }, s.advice.fixes.map((f, n) => h("button", { class: "fix", onclick: async (e) => {
      if (await send(n, e.currentTarget)) toast(`Готово: ${f.label[0].toLowerCase()}${f.label.slice(1)}`, { text: "Вернуть", run: async () => { if (await send("undo")) toast("Вернул как было"); } });
    } }, h("span", null, f.label), f.effect && h("b", null, f.effect)))),
    h("div", { class: "row wrap" }, h("button", { class: "link", onclick: () => go("feed", { search: s.id, tab: "skipped" }) }, "Посмотреть отсеянные"),
      h("div", { class: "grow" }), h("button", { class: "link", onclick: () => menu("Без этого совета", [
        { icon: "check", text: "Оставить как есть", run: () => send("later") },
        { icon: "close", text: "Больше не советовать про это отслеживание", run: () => send("never") }]) }, "Не нужно")));
}
const table = (days) => h("details", { class: "more" }, h("summary", null, "Таблицей"), h("div", { class: "scroll-x" }, h("table", null,
  h("thead", null, h("tr", null, h("th", null, "День"), h("th", { class: "n" }, "Красная цена"), h("th", { class: "n" }, "Обычно"), h("th", { class: "n" }, "Объявл."))),
  h("tbody", null, [...days].reverse().map((d) => h("tr", null, h("td", null, isoDay(d[0])), h("td", { class: "n" }, num(d[1])), h("td", { class: "n" }, `${num(d[2])} – ${num(d[3])}`), h("td", { class: "n" }, num(d[4]))))))));

function more(s) {
  menu(s.name, [
    { icon: "copy", text: "Создать похожее", run: () => go("draft", { draft: { ...s.draft, name: "" } }) },
    { icon: "file", text: "Прислать таблицу в чат", run: async () => { if (await attempt(() => api.post(`searches/${s.id}/export`))) toast("Таблица уже в чате с ботом"); } },
    { icon: "open", text: `Открыть выдачу на ${s.site === "drom" ? "Дроме" : "Авито"}`, run: () => openLink(s.url) },
    { icon: "trash", danger: true, text: "Удалить", run: () => confirm("Удалить отслеживание?", `«${s.name}» и вся его история цен. Сделки останутся. Вернуть будет нельзя.`, "Удалить", async () => {
      if (!(await attempt(() => api.del(`searches/${s.id}`)))) return;
      store.searches = store.searches.filter((x) => x.id !== s.id);
      toast("Удалено"); back();
    }) },
  ]);
}
