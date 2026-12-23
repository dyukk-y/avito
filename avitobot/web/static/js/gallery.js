// Фото объявления: лента, которую листают пальцем, и просмотр во весь экран.
import { h, add, iconBtn, photo } from "./dom.js";

const strip = (urls, title, cls, open, start = 0) => {
  const count = h("span", { class: "nth" });
  const tape = h("div", { class: `tape ${cls}`, tabindex: "0", role: "group", "aria-label": `Фото, всего ${urls.length}` },
    urls.map((u, i) => (open ? h("button", { class: "frame", "aria-label": `Фото ${i + 1} во весь экран`, onclick: () => open(i) }, photo(u, "")) : h("div", { class: "frame" }, photo(u, `${title}, фото ${i + 1}`)))));
  const mark = (i) => { tape.at = Math.min(urls.length - 1, Math.max(0, i)); count.textContent = `${tape.at + 1} из ${urls.length}`; };
  tape.at = start;
  // у закрытой ленты ширины нет — помним последнее, что было на экране
  tape.addEventListener("scroll", () => { if (tape.clientWidth) mark(Math.round(tape.scrollLeft / tape.clientWidth)); }, { passive: true });
  tape.to = (i) => { tape.scrollTo({ left: i * tape.clientWidth, behavior: "instant" }); mark(i); };
  count.textContent = `${start + 1} из ${urls.length}`;
  return { tape, count };
};

export function gallery(urls, title) {
  if (!urls.length) return photo(null);
  const { tape, count } = strip(urls, title, "", (i) => full(urls, title, i, (last) => tape.to(last)));
  return h("div", { class: "gallery" }, tape, urls.length > 1 && count);
}

function full(urls, title, start, closed) {
  const { tape, count } = strip(urls, title, "", null, start);
  const d = h("dialog", { class: "viewer", "aria-label": `Фото: ${title}` });
  d.addEventListener("close", () => { closed(tape.at); d.remove(); });
  tape.addEventListener("click", () => d.close());
  add(d, tape, urls.length > 1 && count, iconBtn("close", "Закрыть", () => d.close()));
  document.body.append(d);
  d.showModal();
  tape.to(start);
  tape.focus({ preventScroll: true });
}
