// Создание и настройка отслеживания: одна форма, наверху — фраза обычными словами, внизу — что получится.
import { h, fill, add, amount, btn, busy, field, iconBtn, manyOf, oneOf, seg, select, sound, tag, toast, toggle, wait } from "./dom.js";
import { ads, cap, every, money, neat, num } from "./fmt.js";
import { attempt, back, backBtn, failed, go, store, syncNav, tab, views } from "./app.js";
import * as api from "./api.js";
import { histogram, reasons } from "./charts.js";
import { row } from "./feed.js";
import { keep, siteTag } from "./searches.js";
import { buzz, openLink } from "./tg.js";

const YEARS = Array.from({ length: 37 }, (_, i) => new Date().getFullYear() + 1 - i);
const isLink = (t) => /(?:https?:\/\/|avito\.ru|drom\.ru)/i.test(t);
const isCar = (d) => d.site === "drom" || store.dict.auto_cats.includes(d.cat);

/** Поле «что ищем»: фраза или ссылка. */
views.ask = ({ focus, value = "", done }) => {
  const input = h("input", { class: "input", placeholder: "iphone 13 до 50к москва", "aria-label": "Что ищем", autocomplete: "off", enterkeyhint: "go", maxlength: 400, value });
  const go1 = iconBtn("go", "Понять", () => run());
  const run = async (text = input.value) => {
    text = text.trim();
    if (!text) { input.focus(); return; }
    input.value = text; input.blur(); busy(go1, true);
    const r = await attempt(() => (isLink(text) ? api.post("link", { url: text }) : api.post("parse", { text })));
    busy(go1, false);
    if (!r) return;
    if (r.item) { go("item", { pk: r.item }); return; }
    ideas.hidden = true;
    done ? done(r) : go("draft", { draft: r.draft, car: r.car, text });
  };
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") run(); });
  if (focus) setTimeout(() => input.focus(), 80);
  const ideas = h("div", { class: "chips gap", hidden: !!value }, store.dict.ideas.map((t) => h("button", { class: "chip", onclick: () => run(t) }, t)));
  return h("div", null, h("div", { class: "ask" }, input, go1), ideas);
};

const HINT = "Обычными словами: товар, цена, город. Или ссылка с Авито и Дрома — на выдачу или на одно объявление.";
views.create = () => h("div", null, h("header", { class: "top" }, h("h1", null, "Новое отслеживание")),
  h("section", { class: "sheet" }, h("h2", null, "Что ищем?"), h("p", { class: "note" }, HINT), views.ask({})),
  h("section", { class: "sheet" }, h("p", { class: "note" }, "Удобнее по пунктам?"), h("div", { class: "row wrap gap" }, ["avito", "drom"].map((s) => btn(`Заполнить форму ${s === "avito" ? "Авито" : "Дрома"}`, async (e) => {
    const b = e.currentTarget; busy(b, true);
    const r = await attempt(() => api.post("draft", { site: s }));
    busy(b, false);
    if (r) go("draft", { draft: r.draft });
  }, "slim")))));

/** Готовый черновик: фразу сверху можно поправить — форма перечитается. */
views.draft = ({ draft, car, text }) => {
  const form = h("div"), open = (d, both) => fill(form, editor(d, { both }));
  open(draft, car);
  return h("div", { class: "docked" }, h("header", { class: "top" }, backBtn(), h("h1", null, "Новое отслеживание")),
    text && h("section", { class: "sheet" }, views.ask({ value: text, done: (r) => open(r.draft, r.car) })), form);
};

views.edit = ({ id }) => {
  const node = h("div", { class: "docked" }, h("header", { class: "top" }, backBtn(), h("h1", null, "Настройка")), h("div", { class: "sheet" }, wait("Открываю настройки…")));
  api.get(`searches/${id}`).then((s) => { node.lastChild.replaceWith(editor(s.draft, { search: s })); syncNav(); }, (e) => node.lastChild.replaceWith(failed(e, back)));
  return node;
};

function editor(start, { both, search }) {
  let d = structuredClone(start), twin = !!both, timer, token = 0;
  const form = h("div"), result = h("div"), sum = h("p", { class: "grow" });
  const node = h("div", null, form, result);
  const changed = (redraw) => {
    if (redraw) draw(); else briefs.forEach((f) => f());
    if (search) { clearTimeout(timer); timer = setTimeout(preview, 350); } else fill(result);
  };
  const set = (key, redraw) => (v) => { d[key] = v; changed(redraw); };

  // Дальше — необязательное: свёрнуто, но в заголовке видно, что выбрано.
  const opened = { junk: false, rules: false, good: false, words: false, notice: false };
  let briefs = [];
  const part = (key, title, brief, ...kids) => {
    const now = h("span", { class: "note" }), show = () => { now.textContent = brief(); };
    briefs.push(show); show();
    return h("details", { class: "sheet part", open: opened[key], ontoggle: (e) => { if (e.target === e.currentTarget) opened[key] = e.target.open; } }, h("summary", null, h("h2", null, title), now), kids);
  };

  // -------- что и где
  const what = () => {
    if (d.manual_url) return h("section", { class: "sheet" }, h("h2", null, "По вашей ссылке"), h("p", { class: "note" }, `Условия выдачи заданы на ${d.site === "drom" ? "Дроме" : "Авито"}. Ниже — фильтры бота поверх них.`),
      h("button", { class: "link", onclick: () => openLink(d.manual_url) }, "Открыть ссылку"), price());
    const avito = d.site === "avito";
    return h("section", { class: "sheet" }, h("h2", null, search ? "Что ищем" : "Как я понял"),
      !search && seg([{ key: "avito", label: "Авито" }, { key: "drom", label: "Дром" }], d.site, async (v) => {
        const r = await attempt(() => api.post("draft", { site: v, draft: d }));
        if (r) { d = r.draft; draw(); } else draw();
      }, "Площадка"),
      avito ? [field("Запрос", h("input", { class: "input", value: d.query || "", maxlength: 100, autocomplete: "off", placeholder: "Например, iphone 13", oninput: (e) => set("query")(e.target.value) })),
        field("Категория", select(store.dict.categories, d.cat || "", set("cat", true)))]
        : [field("Марка", select([{ key: "", label: "Любая" }, ...store.dict.brands], d.brand || "", (v) => { d.brand = v; d.model_name = ""; changed(true); })), d.brand && model()],
      field(avito ? "Город" : "Регион", place()), price());
  };
  const model = () => {
    const id = `m${Math.random().toString(36).slice(2)}`, dl = h("datalist", { id });
    api.get("models", { brand: d.brand }).then((r) => fill(dl, r.items.map((x) => h("option", { value: x }))), () => {});
    return [field("Модель", h("input", { class: "input", list: id, value: d.model_name || "", maxlength: 40, autocomplete: "off", placeholder: "Любая", oninput: (e) => set("model_name")(e.target.value) })), dl];
  };
  const place = () => {
    const key = d.site === "drom" ? "region" : "city", list = h("div", { class: "suggest", hidden: true });
    const input = h("input", { class: "input", value: d.place, autocomplete: "off", "aria-label": "Город", onfocus: () => { input.select(); offer(""); } });
    const pick = (o) => { d[key] = o.key; d.place = o.label; input.value = o.label; list.hidden = true; input.blur(); changed(); };
    const offer = async (q) => {
      let items = store.dict.cities[d.site].slice(0, 6);
      if (q.length > 1) { try { items = (await api.get("places", { site: d.site, q })).items; } catch { return; } if (input.value.trim() !== q) return; }
      fill(list, items.length ? items.map((o) => h("button", { onpointerdown: (e) => e.preventDefault(), onclick: () => pick(o) }, o.label)) : h("p", { class: "note in" }, "Такого города не знаю"));
      list.hidden = false;
    };
    input.addEventListener("input", () => offer(input.value.trim()));
    input.addEventListener("blur", () => setTimeout(() => { list.hidden = true; input.value = d.place; }, 150));
    return h("div", null, input, list);
  };
  const price = () => h("div", { class: "two" }, field("Цена от", amount(d.pmin, set("pmin"), "Любая")), field("Цена до", amount(d.pmax, set("pmax"), "Любая")));

  // -------- машина
  const carSheet = () => {
    if (!isCar(d)) return null;
    const car = (d.car ||= {}), put = (k) => (v) => { car[k] = v; changed(); };
    const years = [{ key: null, label: "Любой" }, ...YEARS.map((y) => ({ key: y, label: String(y) }))];
    return h("section", { class: "sheet" }, h("h2", null, "Машина"), h("div", { class: "two" }, field("Год от", select(years, car.year_min ?? null, put("year_min"))), field("Год до", select(years, car.year_max ?? null, put("year_max")))),
      field("Пробег до, км", amount(car.mileage_max, put("mileage_max"), "Любой")),
      [["gearbox", "Коробка"], ["drive", "Привод"], ["fuel", "Топливо"]].map(([k, name]) => [h("h3", null, name), manyOf(store.dict[k], car[k], put(k), name)]),
      h("div", { class: "gap" }), toggle("Только целые", "Без битых и не на ходу", car.no_damaged, put("no_damaged")),
      !search && both !== undefined && toggle(`Искать и на ${d.site === "drom" ? "Авито" : "Дроме"}`, "Создам два отслеживания с одинаковыми условиями", twin, (v) => { twin = v; }));
  };

  // -------- шлак
  const junkSheet = () => {
    const mine = store.settings.sites[d.site].junk, kind = d.junk || "";
    const rules = new Set(kind === "custom" ? d.junk_rules : kind ? store.dict.presets[d.site][kind] : mine);
    const all = store.dict.rules[d.site === "avito" && isCar(d) ? "avito_auto" : d.site];
    const levels = [{ key: "", label: "Как в настройках" }, ...store.dict.levels.map((l) => ({ key: l.key, label: cap(l.label) })), ...(kind === "custom" ? [{ key: "custom", label: "Свой набор" }] : [])];
    return part("junk", "Кого не присылать", () => levels.find((l) => l.key === kind)?.label || "", oneOf(levels, kind, (v) => { d.junk = v; changed(true); }, "Фильтр шлака"),
      h("details", { class: "more", open: opened.rules, ontoggle: (e) => { opened.rules = e.target.open; } }, h("summary", null, "Правила", h("span", { class: "note" }, `включено ${all.filter((r) => rules.has(r.key)).length} из ${all.length}`)),
        h("div", { class: "rows" }, all.map((r) => toggle(r.label, cap(r.hint), rules.has(r.key), (on) => { on ? rules.add(r.key) : rules.delete(r.key); d.junk = "custom"; d.junk_rules = [...rules]; changed(true); })))));
  };
  // -------- выгода, слова, уведомления
  const goodSheet = () => part("good", "Насколько выгодно", () => [d.below && `дешевле на ${d.below}%`, d.min_score && `оценка от ${d.min_score}`].filter(Boolean).map((t, i) => (i ? t : cap(t))).join(", ") || "Всё подходящее",
    h("h3", null, "Дешевле похожих"), oneOf([{ key: 0, label: "Не важно" }, ...[10, 15, 20, 30].map((n) => ({ key: n, label: `На ${n}%` }))], d.below || 0, set("below"), "Дешевле похожих"),
    h("h3", null, "Оценка объявления"), oneOf([{ key: 0, label: "Любая" }, { key: 50, label: "От 50" }, { key: 65, label: "От 65, хорошие" }, { key: 80, label: "От 80, лучшие" }], d.min_score || 0, set("min_score"), "Оценка"));
  const wordSheet = () => part("words", d.site === "avito" ? "Слова и продавцы" : "Слова", () => [d.include, d.own_stop && `без «${d.own_stop}»`, d.site === "avito" && d.private && "частные", d.site === "avito" && d.delivery && "с доставкой",
    d.site === "avito" && d.exact && "точная версия", d.site === "avito" && d.title_only && "по названию"].filter(Boolean).map((t, i) => (i ? t : cap(t))).join(", ") || "Не заданы",
    field("Должно быть", h("input", { class: "input", value: d.include || "", placeholder: "256 гб, полный комплект", oninput: (e) => set("include")(e.target.value) }), "Через запятую — достаточно любого. Нужны все сразу — соедините плюсом: 256 + чек."),
    field("Не должно быть", h("input", { class: "input", value: d.own_stop || "", placeholder: "витрина, реплика", oninput: (e) => set("own_stop")(e.target.value) }), "Отрицания понимаю: «не реплика» придёт."),
    d.site === "avito" && !d.manual_url && [h("div", { class: "gap rows" },
      toggle("Только частные продавцы", "", d.private, set("private")), toggle("С Авито Доставкой", "", d.delivery, set("delivery")),
      toggle("Искать только в названиях", "Точнее, но часть объявлений потеряется", d.title_only, set("title_only")),
      !isCar(d) && toggle("Только эта версия", "Ищете iPhone 13 — не присылать 13 Pro и 13 mini", d.exact, set("exact")))]);
  const noticeSheet = () => part("notice", "Уведомления", () => cap(every(d.interval)) + (!d.silent ? "" : d.loud_good ? ", звук у выгодных" : ", без звука"),
    field("Проверять", select(store.dict.intervals.filter((n) => n >= store.limits.interval || n === d.interval).map((n) => ({ key: n, label: cap(every(n)) })), d.interval, set("interval"))),
    h("h3", null, "Звук"), sound(d, (v) => { d.loud_good = v.loud_good; set("silent")(v.silent); }), h("p", { class: "note small gap" }, "Выгодные — дешевле похожих на 10% или с оценкой от 80."),
    field("Название", h("input", { class: "input", value: d.name || "", placeholder: d.auto_name, maxlength: 60, oninput: (e) => set("name")(e.target.value) })));

  const save = btn(search ? "Сохранить" : "Начать следить", async () => {
    busy(save, true);
    const r = await attempt(() => (search ? api.patch(`searches/${search.id}`, { draft: d }) : api.post("searches", { draft: d, both: twin && isCar(d) })));
    if (!r) { busy(save, false); return; }
    buzz();
    if (search) {
      keep(r); back(); toast(r.changed ? "Сохранено. Запоминаю новую выдачу…" : "Сохранено");
      if (r.changed) api.post(`searches/${r.id}/check`).then(keep, () => {});
      return;
    }
    r.items.forEach(keep);
    launch(r.items);
  }, "main");
  const probe = btn("Узнать цены", async () => {
    busy(probe, true); fill(result, h("section", { class: "sheet" }, wait(`Смотрю, что продают на ${d.site === "drom" ? "Дроме" : "Авито"}…`)));
    result.scrollIntoView({ block: "center" });
    const r = await attempt(() => api.post("estimate", { draft: d }));
    busy(probe, false);
    fill(result, r && estimate(r));
    if (r) result.scrollIntoView();
  });

  async function preview() {
    const my = ++token;
    try {
      const r = await api.post(`searches/${search.id}/preview`, { draft: d });
      if (my !== token) return;
      d.auto_name = r.draft.auto_name;
      sum.className = "grow";
      fill(sum, r.changed ? "Изменится сама выдача — запомню её заново" : r.total ? [h("b", null, `Подойдут ${num(r.passed)} из ${num(r.total)}`), r.reasons[0] && h("span", { class: "note small" }, `, мешает: ${r.reasons[0][0]}`)] : "Выдача ещё не проверена");
    } catch (e) { if (my === token) { sum.className = "grow bad"; sum.textContent = e.message; } }
  }

  const dock = h("div", { class: "dock" }, h("div", null, search ? [sum, save] : [probe, save]));
  if (search) save.classList.add("fit");
  const draw = () => { briefs = []; fill(form, what(), carSheet(), junkSheet(), goodSheet(), wordSheet(), noticeSheet()); };
  draw();
  add(node, dock);
  if (search) preview();
  return node;
}

function estimate(r) {
  if (!r.total) return h("section", { class: "sheet" }, h("h2", null, "Объявлений нет"), h("p", { class: "note" }, r.empty ? "Сейчас по таким условиям никто не продаёт. Можно следить — придёт первое же." : "Сайт отдал пустую страницу — возможно, принял бота за робота. Попробуйте чуть позже."));
  return [h("section", { class: "sheet" }, h("h2", null, "Сколько это стоит"),
    r.stats ? [h("div", { class: "row wrap" }, h("div", null, h("p", { class: "note small" }, "Красная цена"), tag(neat(r.stats.median), false, "big"))),
      h("dl", { class: "params gap" }, h("dt", null, "Купить выгодно"), h("dd", null, `до ${money(neat(r.buy))}`), h("dt", null, "Продать быстро"), h("dd", null, `за ${money(neat(r.stats.low))}`), h("dt", null, "Продать не спеша"), h("dd", null, `за ${money(neat(r.stats.high))}`)), h("div", { class: "gap" }), histogram(r.prices, r.stats)]
      : h("p", { class: "note" }, "Нормальных объявлений с ценой меньше пяти — честно назвать цену не могу."),
    h("h3", null, `Подходят ${num(r.passed)} из ${num(r.total)}`), r.reasons.length > 0 && reasons(r.reasons, r.total)),
  r.best.length > 0 && h("section", { class: "sheet flush" }, h("h2", { class: "in" }, "Лучшие прямо сейчас"), r.best.map((c) => row(c, { side: null, open: async () => {
    toast("Открываю объявление…");
    const x = await attempt(() => api.post("link", { url: c.url }));
    if (x?.item) go("item", { pk: x.item });
  } })))];
}

/** Первая проверка сразу после создания — и что из неё вышло. */
function launch(items) {
  tab("searches");
  go("launch", { items });
}
views.launch = ({ items }) => {
  const node = h("div", null, h("header", { class: "top" }, backBtn(), h("h1", null, items.length > 1 ? "Отслеживания созданы" : "Отслеживание создано")));
  let all = Promise.resolve();
  for (const s of items) {
    const box = h("section", { class: "sheet" }, h("h2", null, s.name, " ", siteTag(s)), wait(`Первый раз смотрю выдачу на ${s.site === "drom" ? "Дроме" : "Авито"}…`));
    add(node, box);
    all = all.then(() => api.post(`searches/${s.id}/check`)).then((r) => {
      keep(r);
      fill(box, h("h2", null, r.name, " ", siteTag(r)), r.result.ok ? [h("p", null, `Запомнил ${ads(r.count)}. Новые пришлю в чат.`), r.count > 0 && h("p", { class: "note" }, r.passed === r.count ? "Подходят все." : `Подходят ${num(r.passed)}, остальные отсеяны.`),
        r.stats && h("div", { class: "gap" }, h("p", { class: "note small" }, "Красная цена"), tag(neat(r.stats.median), false, "mid"))]
        : h("p", { class: "bad" }, `Не получилось: ${r.result.error}. Бот попробует ещё раз сам.`), r.result.notes.map((t) => h("p", { class: "note gap" }, t.replace(/^[^\p{L}«]+/u, ""))),
      h("div", { class: "row wrap gap" }, btn("Открыть", () => go("search", { id: r.id }), "slim"), r.passed > 0 && btn("Что уже продают", () => tab("feed", { search: r.id }), "slim main")));
    }, (e) => fill(box, h("h2", null, s.name), h("p", { class: "note" }, `${e.message}. Бот проверит сам через пару минут.`)));
  }
  return node;
};
