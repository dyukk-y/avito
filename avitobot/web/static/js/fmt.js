const nf = new Intl.NumberFormat("ru-RU");
export const num = (n) => nf.format(n);
export const money = (n) => (n ? `${nf.format(n)}\u00a0₽` : "цена не указана");
/** Три значащие цифры: медиана 13 852 ₽ — ложная точность. */
export const neat = (n) => { if (!n) return n; const p = 10 ** Math.max(0, Math.floor(Math.log10(n)) - 2); return Math.round(n / p) * p; };
const trim = (x, d) => x.toFixed(d).replace(/\.?0+$/, "").replace(".", ",");
/** Коротко для графиков; top — самое большое число рядом: «9 тыс» и «11 тыс», а не «9 000» и «11 тыс». */
export const short = (n, top = n) => (top >= 1e6 ? `${trim(n / 1e6, 2)}\u00a0млн` : top >= 1e4 ? `${trim(n / 1e3, top < 1e5 ? 1 : 0)}\u00a0тыс` : nf.format(n));
export const plural = (n, one, few, many) => {
  const a = Math.abs(n) % 100, b = a % 10;
  return a > 10 && a < 20 ? many : b === 1 ? one : b > 1 && b < 5 ? few : many;
};
export const count = (n, one, few, many) => `${num(n)}\u00a0${plural(n, one, few, many)}`;
export const ads = (n) => count(n, "объявление", "объявления", "объявлений");
export function ago(sec) {
  if (!sec) return "ещё не было";
  const m = Math.max(0, Math.round(Date.now() / 60000 - sec / 60));
  if (m < 1) return "только что";
  if (m < 60) return `${m} мин назад`;
  if (m < 60 * 24) return `${Math.round(m / 60)} ч назад`;
  if (m < 60 * 48) return "вчера";
  return `${count(Math.round(m / 1440), "день", "дня", "дней")} назад`;
}
export const when = (sec) => new Date(sec * 1000).toLocaleString("ru-RU", { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" });
export const day = (sec) => new Date(sec * 1000).toLocaleDateString("ru-RU", { day: "numeric", month: "short" });
export const isoDay = (s) => new Date(`${s}T12:00:00`).toLocaleDateString("ru-RU", { day: "numeric", month: "short" });
export const every = (sec) => (sec >= 3600 ? `раз в ${count(sec / 3600, "час", "часа", "часов")}`.replace("раз в 1\u00a0час", "раз в час") : `каждые ${sec / 60} мин`);
export const versus = (d) => (d === null || d === undefined ? "" : d <= -3 ? `на ${-d}% дешевле похожих` : d >= 3 ? `на ${d}% дороже похожих` : "по цене похожих");
export const siteName = { avito: "Авито", drom: "Дром" };
export const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
