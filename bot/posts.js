// Перетворення звичайного поста (фото + підпис) на «статтю» з кнопками в тексті.
// Позиції entities у Telegram рахуються в UTF-16, як і рядки в JS, тож зсуви збігаються.

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

// Колір кнопки за словом у її тексті; решта посилань лишаються звичайними посиланнями
// Суцільний фон Telegram дає лише стилю primary (колір теми); danger і success — напівпрозорі
const BUTTONS = [["ПРИДБАТИ", "danger"], ["ДОДАТКОВІ", "danger"], ["КАТАЛОГ", "primary"]];
const INLINE = { bold: "b", italic: "i", underline: "u", strikethrough: "s", spoiler: "tg-spoiler", code: "code" };

const buttonFor = (text, e) => {
  if (e.type !== "text_link") return null;
  const label = text.slice(e.offset, e.offset + e.length).toUpperCase();
  return BUTTONS.find(([w]) => label.includes(w)) || null;
};

// HTML для шматка тексту [from, to)
function inline(text, ents, from, to) {
  const cover = ents.filter((e) => e.offset < to && e.offset + e.length > from);
  const cuts = new Set([from, to]);
  for (const e of cover) { cuts.add(Math.max(from, e.offset)); cuts.add(Math.min(to, e.offset + e.length)); }
  const pts = [...cuts].sort((a, b) => a - b);
  let out = "";
  for (let i = 0; i + 1 < pts.length; i++) {
    const [a, b] = [pts[i], pts[i + 1]];
    const on = cover.filter((e) => e.offset <= a && e.offset + e.length >= b);
    let h = esc(text.slice(a, b)).replace(/\n/g, "<br>");
    const emoji = on.find((e) => e.type === "custom_emoji");
    if (emoji) h = `<tg-emoji emoji-id="${esc(emoji.custom_emoji_id)}">${h}</tg-emoji>`;
    for (const e of on) if (INLINE[e.type]) h = `<${INLINE[e.type]}>${h}</${INLINE[e.type]}>`;
    const link = on.find((e) => e.type === "text_link");
    if (link) h = `<a href="${esc(link.url)}">${h}</a>`;
    out += h;
  }
  return out;
}

// Рядок із кнопкою: перший емодзі рядка стає іконкою кнопки, стрілки-прикраси праворуч зникають
// icons — обрані власником іконки: одна на всі кнопки або по одній у порядку BUTTONS
function buttonLine(text, ents, from, to, icons) {
  const links = ents.filter((e) => e.offset >= from && e.offset + e.length <= to && buttonFor(text, e));
  if (!links.length) return null;
  return links.map((e, i) => {
    const kind = buttonFor(text, e), style = kind[1];
    const own = icons.length === 1 ? icons[0] : icons[BUTTONS.indexOf(kind)];
    const left = i ? links[i - 1].offset + links[i - 1].length : from;
    const icon = ents.find((x) => x.type === "custom_emoji" && x.offset >= left && x.offset < e.offset);
    const pic = own ? `<tg-emoji emoji-id="${esc(own.id)}">${esc(own.alt)}</tg-emoji> ` : icon ? inline(text, [icon], icon.offset, icon.offset + icon.length) + " " : "";
    const label = esc(text.slice(e.offset, e.offset + e.length).trim());
    return `<tg-button type="url"${style ? ` style="${style}"` : ""} url="${esc(e.url)}">${pic}${label}</tg-button>`;
  }).join(" ");
}

// Telegram показує сусідні абзаци без відступу, тож порожні рядки зберігаємо явно в одному абзаці
function paragraphs(text, ents, from, to, icons) {
  const lines = [];
  for (let a = from; a <= to;) {
    let b = text.indexOf("\n", a);
    if (b < 0 || b > to) b = to;
    lines.push(text.slice(a, b).trim() ? buttonLine(text, ents, a, b, icons) || inline(text, ents, a, b) : "");
    a = b + 1;
  }
  while (lines.length && !lines[0]) lines.shift();
  while (lines.length && !lines[lines.length - 1]) lines.pop();
  return lines.length ? `<p>${lines.map((l) => l || "&nbsp;").join("<br>")}</p>` : "";
}

export function hasButtons(text, ents = []) {
  return ents.some((e) => buttonFor(text, e));
}

/** Якщо повідомлення складається лише з анімованих емодзі — повертає їх, інакше null. */
export function onlyEmoji(text, ents = []) {
  const list = ents.filter((e) => e.type === "custom_emoji").sort((a, b) => a.offset - b.offset);
  if (!list.length) return null;
  let rest = "", pos = 0;
  for (const e of list) { rest += text.slice(pos, e.offset); pos = e.offset + e.length; }
  if ((rest + text.slice(pos)).trim()) return null;
  return list.map((e) => ({ id: e.custom_emoji_id, alt: text.slice(e.offset, e.offset + e.length) }));
}

/** Готує rich_message для sendRichMessage. photos — масив file_id. */
export function toRich(text, ents = [], photos = [], icons = []) {
  const imgs = photos.map((_, i) => `<img src="tg://photo?id=p${i}"/>`).join("");
  let html = photos.length > 1 ? `<tg-collage>${imgs}</tg-collage>` : imgs;
  const quotes = ents.filter((e) => e.type === "blockquote" || e.type === "expandable_blockquote").sort((a, b) => a.offset - b.offset);
  let pos = 0;
  for (const q of quotes) {
    html += paragraphs(text, ents, pos, q.offset, icons);
    const tag = q.type === "expandable_blockquote" ? "blockquote expandable" : "blockquote";
    html += `<${tag}>${inline(text, ents, q.offset, q.offset + q.length)}</blockquote>`;
    pos = q.offset + q.length;
  }
  html += paragraphs(text, ents, pos, text.length, icons);
  const msg = { html };
  if (photos.length) msg.media = photos.map((f, i) => ({ id: `p${i}`, media: { type: "photo", media: f } }));
  return msg;
}
