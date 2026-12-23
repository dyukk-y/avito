import { h, fill, btn, field, iconBtn, oneOf, seg, select, sound, toast, toggle } from "./dom.js";
import { cap, count, every } from "./fmt.js";
import { attempt, store, views } from "./app.js";
import * as api from "./api.js";

const HOURS = Array.from({ length: 24 }, (_, i) => ({ key: i, label: `${i}:00` }));
let site = "avito", open = false;

views.settings = () => {
  const node = h("div");
  const save = async (path, data, quiet) => {
    const r = await attempt(() => api.patch(path, data));
    if (r) store.settings = r;
    if (!quiet || !r) draw();
    return !!r;
  };
  const common = (data, quiet) => save("settings", data, quiet), own = (data, quiet) => save(`settings/${site}`, data, quiet);
  const text = (value, placeholder, limit, change) => { const i = h("input", { class: "input", value: value || "", placeholder, maxlength: limit, autocomplete: "off", onchange: () => change(i.value) }); return i; };

  const draw = () => {
    const s = store.settings, p = s.sites[site], rules = new Set(p.junk), all = store.dict.rules[site === "avito" ? "avito_auto" : "drom"];
    const add = text("", "Например: отправите в Казань?", 200, () => {});
    fill(node, h("header", { class: "top" }, h("h1", null, "Настройки")),
      h("section", { class: "sheet" }, h("h2", null, "Авито и Дром настраиваются отдельно"), seg([{ key: "avito", label: "Авито" }, { key: "drom", label: "Дром" }], site, (v) => { site = v; draw(); }, "Площадка"),
        h("h3", null, "Фильтр шлака"), oneOf([...store.dict.levels.map((l) => ({ key: l.key, label: cap(l.label) })), ...(p.level === "custom" ? [{ key: "custom", label: "Свой набор" }] : [])], p.level, (v) => own({ junk: v }), "Фильтр шлака"),
        h("details", { class: "more", open, ontoggle: (e) => { open = e.target.open; } }, h("summary", null, "Правила", h("span", { class: "note" }, `включено ${all.filter((r) => rules.has(r.key)).length} из ${all.length}`)),
          h("div", { class: "rows" }, all.map((r) => toggle(r.label, cap(r.hint), rules.has(r.key), (on) => { on ? rules.add(r.key) : rules.delete(r.key); own({ junk: [...rules] }); })))),
        h("details", { class: "more", open: true }, h("summary", null, "Что присылать"),
          field("Не старше", select(store.dict.ages.map((n) => ({ key: n, label: n > 24 ? count(n / 24, "день", "дня", "дней") : count(n, "час", "часа", "часов") })), p.max_age, (v) => own({ max_age: v }, true)), "Старше — это поднятые за деньги объявления, а не новые."),
          field("Сообщать, если подешевело", select(store.dict.drops.map((n) => ({ key: n, label: n ? `От ${n}%` : "Не сообщать" })), p.drop, (v) => own({ drop: v }, true))),
          field("Стоп-слова для всех отслеживаний", text(p.stop, "витрина, восстановленный", 500, (v) => own({ stop: v }).then((ok) => ok && toast("Стоп-слова сохранены")))),
          h("div", { class: "gap" }), toggle("Читать объявление целиком", "Перед отправкой открываю его и проверяю весь текст: часть шлака видна только внутри", p.deep, (v) => own({ deep: v }, true))),
        h("details", { class: "more", open: true }, h("summary", null, "Для новых отслеживаний"),
          field(site === "drom" ? "Регион" : "Город", select([{ key: null, label: "Спрашивать каждый раз" }, ...(p.city !== null && !store.dict.cities[site].some((c) => c.key === p.city) ? [{ key: p.city, label: p.place }] : []), ...store.dict.cities[site]], p.city, (v) => own({ city: v }, true))),
          field("Проверять", select(store.dict.intervals.filter((n) => n >= store.limits.interval).map((n) => ({ key: n, label: cap(every(n)) })), p.interval, (v) => own({ interval: v }, true))),
          h("h3", null, "Звук уведомлений"), sound(p, (v) => own(v, true)), h("p", { class: "note small gap" }, "Выгодные — дешевле похожих на 10% или с оценкой от 80."))),
      h("section", { class: "sheet" }, h("h2", null, "Уведомления"), toggle("Тихие часы", "Ночью объявления копятся и приходят утром одной сводкой, а сайты проверяются реже", !!s.quiet, (on) => common({ quiet: on ? [23, 8] : null })),
        s.quiet && h("div", { class: "two" }, field("С", select(HOURS, s.quiet[0], (v) => common({ quiet: [v, s.quiet[1]] }))), field("До", select(HOURS, s.quiet[1], (v) => common({ quiet: [s.quiet[0], v] })))),
        toggle("Сводка дня", "Раз в сутки: сколько нового и лучшее за день", s.digest !== null, (on) => common({ digest: on ? 20 : null })), s.digest !== null && field("Во сколько", select(HOURS, s.digest, (v) => common({ digest: v }))),
        toggle("С фотографиями", "Карточка в чате приходит с фото", s.photos, (v) => common({ photos: v }, true)), h("p", { class: "note small gap" }, `Время: ${s.timezone.replace("_", " ")}`)),
      h("section", { class: "sheet" }, h("h2", null, "Сообщения продавцу"), h("p", { class: "note" }, "Как выглядит готовое сообщение."), seg([{ key: "full", label: "Списком" }, { key: "short", label: "Одной строкой" }], s.style, (v) => common({ style: v }, true), "Вид сообщения"),
        field("Подпись", text(s.signature, "Ваше имя", 40, (v) => common({ signature: v }).then((ok) => ok && toast("Подпись сохранена")))),
        h("h3", null, "Мои вопросы"), h("div", { class: "rows" }, s.templates.map((t) => h("div", { class: "row" }, h("p", { class: "grow" }, t.text), iconBtn("close", `Удалить вопрос: ${t.text}`, async () => { const r = await attempt(() => api.del(`templates/${t.id}`)); if (r) { store.settings = r; draw(); } })))),
        s.templates.length < 8 && h("div", { class: "row gap" }, h("div", { class: "grow" }, add), btn("Добавить", async () => { const r = await attempt(() => api.post("templates", { text: add.value })); if (r) { store.settings = r; draw(); toast("Вопрос появится в каждом объявлении"); } }))),
      s.sellers.length > 0 && h("section", { class: "sheet" }, h("h2", null, "Чёрный список"), h("p", { class: "note" }, "Объявления этих продавцов не приходят."), h("div", { class: "rows" }, s.sellers.map((x) => h("div", { class: "row" }, h("p", { class: "grow" }, x.name),
        btn("Вернуть", async () => { const r = await attempt(() => api.del(`sellers/${x.id}`)); if (r) { store.settings = r; draw(); toast("Продавец снова виден"); } }, "slim"))))),
      store.user.admin && h("section", { class: "sheet" }, h("h2", null, "Администрирование"), h("p", { class: "note" }, "Приглашения, прокси и лимиты — в чате с ботом, команда /admin.")));
  };
  draw();
  return node;
};
