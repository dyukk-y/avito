import { h, fill, add, btn, iconBtn, isSale, photo, select, tag, toast, wait } from "./dom.js";
import { ago, ads, cap, count, money, num, versus } from "./fmt.js";
import { attempt, failed, go, store, tab, views } from "./app.js";
import * as api from "./api.js";
import { tick } from "./tg.js";

const TABS = [["all", "Подходят"], ["deals", "Дешевле похожих"], ["dropped", "Подешевели"], ["skipped", "Отсеяны"]];
const SORTS = [{ key: "new", label: "Сначала новые" }, { key: "score", label: "Сначала лучшие" }, { key: "cheap", label: "Сначала дешёвые" }, { key: "diff", label: "Выгоднее похожих" }];

export function star(c, onchange) {
  const b = iconBtn("star", "В сделки", async () => {
    const on = b.getAttribute("aria-pressed") !== "true";
    tick(); b.setAttribute("aria-pressed", String(on));
    const r = await attempt(() => api.post(`items/${c.pk}/fav`, { on }));
    if (!r) { b.setAttribute("aria-pressed", String(!on)); return; }
    c.fav = on;
    store.deals += on ? 1 : -1;
    if (on) toast("Слежу за ценой этого объявления", { text: "Открыть сделку", run: () => go("deal", { deal: r.fav }) });
    onchange?.(r.fav);
  }, { "aria-pressed": String(!!c.fav) });
  return b;
}

export function row(c, opts = {}) {
  const el = h("article", { class: `item ${c.reason ? "off" : ""}` },
    h("button", { class: "open", "aria-label": `${c.title}, ${money(c.price)}`, onclick: () => (opts.open ? opts.open(c) : go("item", { pk: c.pk })) }),
    photo(c.img),
    h("div", null,
      h("span", { class: "name" }, c.title),
      h("div", { class: "line" }, tag(c.price, !c.reason && isSale(c)), c.drop >= 1 && h("span", { class: "was" }, num(c.first)),
        !c.reason && c.diff !== null && c.diff !== undefined && Math.abs(c.diff) >= 3 && h("span", { class: `pct ${c.diff < 0 ? "good" : "note"}` }, versus(c.diff))),
      c.specs && h("p", { class: "meta" }, c.specs),
      c.reason && h("p", { class: "meta bad" }, cap(c.reason)),
      h("p", { class: "meta" }, [c.place, c.seen && ago(c.seen)].filter(Boolean).join(", ")),
      c.reason ? null : c.risk ? h("p", { class: "meta bad" }, "Есть тревожные признаки")
        : c.score >= 65 && h("p", { class: "meta good" }, `Оценка ${c.score} из 100`)),
    opts.side === undefined ? h("div", { class: "act" }, c.pk && star(c)) : opts.side);
  return el;
}

function hero(c) {
  return h("section", { class: "shelf" },
    h("button", { class: "wide photo", "aria-label": `Открыть: ${c.title}`, onclick: () => go("item", { pk: c.pk }) }, [...photo(c.img).childNodes]),
    h("div", { class: "rail" }),
    h("div", { class: "hang" }, tag(c.price, isSale(c), "big")),
    h("div", { class: "body" },
      h("div", { class: "row" }, h("div", { class: "grow" }, h("h2", null, c.title),
        h("p", { class: "note" }, `Находка дня${c.diff !== null && c.diff <= -3 ? `: ${versus(c.diff)}` : `, оценка ${c.score} из 100`}`)), star(c))));
}

const chosen = { tab: "all", sort: "new", search: "", q: "" };

views.feed = (params) => {
  if (params.search !== undefined) Object.assign(chosen, { search: String(params.search), tab: params.tab || "all", q: "" });
  if (!store.searches.length) return welcome();
  const list = h("section", { class: "sheet flush" }), head = h("h1", null, "Лента"), best = h("div"), more = h("div");
  const node = h("div", null);
  let offset = 0, token = 0, seen = [];
  const load = async (reset) => {
    const my = ++token;
    if (reset) { offset = 0; seen = []; fill(list, h("div", { class: "empty" }, wait("Собираю ленту…"))); fill(more); }
    let r;
    try {
      r = await api.get("feed", { tab: chosen.tab, sort: chosen.sort, offset, ...(chosen.search && { search: chosen.search }), ...(chosen.q && { q: chosen.q }) });
    } catch (e) { if (my === token) fill(list, failed(e, () => load(true))); return; }
    if (my !== token) return;
    head.textContent = r.fresh ? `За сутки ${count(r.fresh, "новое", "новых", "новых")}` : "За сутки ничего нового";
    if (reset) {
      const top = chosen.tab === "all" && chosen.sort === "new" && !chosen.q && r.best;      // находка — на полке, в списке её не повторяем
      fill(list); fill(best, top && hero(top)); drawTabs(r.counts);
      if (top) seen.push(top.pk);
      if (!r.items.length) add(list, empty(r));
    }
    for (const c of r.items) if (!seen.includes(c.pk)) { seen.push(c.pk); add(list, row(c)); }
    offset += r.items.length;
    fill(more, r.more && h("div", { class: "sheet" }, btn(`Показать ещё, осталось ${num(r.total - offset)}`, () => load(false), "wide")));
  };
  const tabs = h("div", { class: "chips scroll bar", role: "group", "aria-label": "Что показать" });
  const drawTabs = (counts = {}) => fill(tabs, TABS.map(([key, label]) => h("button", { class: "chip", "aria-pressed": String(chosen.tab === key), onclick: () => {
    chosen.tab = key; tick(); drawTabs(counts); load(true);
  } }, counts[key] === undefined ? label : `${label} ${num(counts[key])}`)));
  drawTabs();
  const find = h("input", { class: "input", type: "search", placeholder: "Поиск в ленте", "aria-label": "Поиск в ленте", value: chosen.q, enterkeyhint: "search" });
  let timer;
  find.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => { chosen.q = find.value.trim(); load(true); }, 350); });
  const tools = h("div", { class: "sheet", hidden: !chosen.q && !chosen.search && chosen.sort === "new" }, find,
    h("div", { class: "two gap" },
      select([{ key: "", label: "Все отслеживания" }, ...store.searches.map((s) => ({ key: String(s.id), label: s.name }))], chosen.search, (v) => { chosen.search = v; load(true); }, "Отслеживание"),
      select(SORTS, chosen.sort, (v) => { chosen.sort = v; load(true); }, "Порядок")));
  add(node, h("header", { class: "top" }, head, iconBtn("search", "Поиск и порядок", () => { tools.hidden = !tools.hidden; if (!tools.hidden) find.focus(); }),
    iconBtn("refresh", "Обновить", () => load(true))), tools, best, tabs, h("div", { class: "gap" }), list, more);
  load(true);
  return node;
};

function empty(r) {
  const name = store.searches.find((s) => String(s.id) === chosen.search)?.name;
  const text = {
    all: ["Пока пусто", r.counts.skipped ? `Все ${ads(r.counts.skipped)} отсеяны фильтрами. Посмотрите, за что, — может быть, условия слишком строгие.` : "Новые объявления появятся здесь и придут в чат."],
    deals: ["Дешевле похожих сейчас нет", "Как только появится — придёт в чат. Чтобы сравнивать, нужно хотя бы пять похожих объявлений."],
    dropped: ["Никто не снизил цену", "Когда продавец уступит, объявление появится здесь."],
    skipped: ["Ничего не отсеяно", "Здесь видно всё, что не прошло фильтры, и почему."],
  }[chosen.tab];
  return h("div", { class: "empty" }, h("h2", null, chosen.q ? "Ничего не нашлось" : text[0]), h("p", { class: "note" }, chosen.q ? `По словам «${chosen.q}»${name ? ` в «${name}»` : ""} ничего нет.` : text[1]),
    chosen.tab === "all" && r.counts.skipped > 0 && !chosen.q && btn("Посмотреть отсеянные", () => { chosen.tab = "skipped"; tab("feed"); }));
}

function welcome() {
  return h("div", null, h("header", { class: "top" }, h("h1", null, "Что будем искать?")),
    h("section", { class: "sheet" }, h("p", null, "Напишите товар, цену и город обычными словами. Бот начнёт следить и пришлёт новое в чат, а перекупов, копии и мошенников отсеет."),
      h("div", { class: "gap" }), views.ask({ focus: false })));
}
