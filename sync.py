"""Синхронізує каталог з Telegram-каналом.

Читає всі пости каналу, додає нові фігурки, прибирає видалені й оновлює змінені
(ціна, опис). Нові фото завантажує, фото видалених постів стирає.

Налаштування — змінні середовища (на GitHub вони задаються як Secrets):
    TG_API_ID, TG_API_HASH  — з https://my.telegram.org
    TG_SESSION              — рядок сесії з login.py
    TG_CHANNEL              — @username каналу або його числовий id
"""
import asyncio
import json
import os
import re
import sys
import unicodedata
from pathlib import Path
from zoneinfo import ZoneInfo

from telethon import TelegramClient
from telethon.helpers import add_surrogate, del_surrogate
from telethon.sessions import StringSession
from telethon.tl import functions, types

HERE = Path(__file__).resolve().parent
PHOTOS = HERE / "photos"
DATA = HERE / "data.js"
UPDATES = HERE / "updates.js"
UPDATE_WORD = "ОНОВЛЕННЯ"  # пост про нову поставку, поки фігурки не викладені окремо


def clean(s):
    # Прибирає емодзі та пробіли на краях: "🧬AMERICA CHAVEZ #1002 " -> "AMERICA CHAVEZ #1002"
    s = s.strip()
    while s and (unicodedata.category(s[0]) in ("So", "Sk", "Cf", "Mn") or s[0] in "️‍"):
        s = s[1:].lstrip()
    while s and (unicodedata.category(s[-1]) in ("So", "Sk", "Cf", "Mn") or s[-1] in "️‍"):
        s = s[:-1].rstrip()
    return s


def entities_text(text, entities):
    t = add_surrogate(text)
    return [(e, del_surrogate(t[e.offset:e.offset + e.length])) for e in entities or []]


def parse_post(text, entities):
    """Розбирає текст поста. Повертає dict або None, якщо це не товар."""
    if "ПРИДБАТИ" not in text:
        return None
    ents = entities_text(text, entities)
    of = lambda cls: [s for e, s in ents if isinstance(e, cls)]

    tags = [s.lstrip("#").lower() for s in of(types.MessageEntityHashtag)]
    tags = [t for t in tags if re.search(r"[^\d]", t)]
    series = next((clean(s) for s in of(types.MessageEntityItalic) if clean(s)), "")
    names = [clean(s) for s in of(types.MessageEntityBold)
             if re.search(r"[A-Za-zА-Яа-яІіЇїЄє]", s) and "грн" not in s]
    name = names[0] if names else ""
    price = re.search(r"(\d[\d\s]*)\s*грн", text)
    links = {s.strip(): e.url for e, s in ents if isinstance(e, types.MessageEntityTextUrl)}
    link = lambda word: next((u for s, u in links.items() if word in s), "")
    quote = of(types.MessageEntityBlockquote)
    num = re.search(r"#\s*(\d+)\s*$", name)
    return {
        "tags": tags,
        "series": series,
        "name": re.sub(r"\s*#\s*\d+\s*$", "", name).strip(),
        "num": num.group(1) if num else "",
        "price": int(re.sub(r"\s", "", price.group(1))) if price else None,
        "buy": link("ПРИДБАТИ"),
        "extra": link("ДОДАТКОВІ"),
        "desc": quote[0].strip() if quote else "",
    }


# Пости-«статті» з кнопками в тексті (їх робить бот, див. bot/posts.js) мають іншу будову,
# ніж звичайні. Зводимо їх до того самого вигляду — текст + entities, далі працює parse_post.
RICH_ENTITY = {
    types.TextBold: types.MessageEntityBold,
    types.TextItalic: types.MessageEntityItalic,
    types.TextHashtag: types.MessageEntityHashtag,
}


def flatten_rich(rich):
    """RichMessage -> (текст, entities, фото в порядку показу)."""
    out, ents, photos = [], [], []
    by_id = {p.id: p for p in rich.photos if isinstance(p, types.Photo)}
    size = 0  # довжина в UTF-16, як у звичайних entities

    def put(s):
        nonlocal size
        out.append(s)
        size += len(add_surrogate(s))

    def text(t):
        start = size
        if isinstance(t, types.TextConcat):
            for x in t.texts:
                text(x)
        elif isinstance(t, types.TextCustomEmoji):
            put(t.alt)
        elif isinstance(t, types.TextPlain):
            put(t.text)
        elif not isinstance(getattr(t, "text", None), (str, type(None))):
            text(t.text)
        elif getattr(t, "text", None):
            put(t.text)
        if size == start:
            return
        if type(t) in RICH_ENTITY:
            ents.append(RICH_ENTITY[type(t)](start, size - start))
        url = t.url if isinstance(t, types.TextUrl) else getattr(t.type, "url", None) if isinstance(t, types.TextButton) else None
        if url:
            ents.append(types.MessageEntityTextUrl(start, size - start, url))

    def block(b):
        start = size
        if isinstance(b, types.PageBlockPhoto):
            if b.photo_id in by_id:
                photos.append(by_id[b.photo_id])
            return
        if isinstance(b, types.PageBlockButtonRow):
            for x in b.buttons:
                text(x)
                put("\n")
            return
        for x in getattr(b, "items", None) or getattr(b, "blocks", None) or []:
            if hasattr(x, "CONSTRUCTOR_ID"):
                block(x)
        t = getattr(b, "text", None)
        if t is not None and not isinstance(t, str):
            text(t)
        if isinstance(b, (types.PageBlockBlockquote, types.PageBlockBlockquoteBlocks)) and size > start:
            ents.append(types.MessageEntityBlockquote(start, size - start))
        if size > start:
            put("\n")

    for b in rich.blocks:
        block(b)
    return "".join(out).replace("\xa0", " "), ents, photos


async def read_group(client, channel, msgs):
    """Для поста (або альбому) повертає (тексти, фото): тексти — [(message, текст, entities)],
    фото — [(назва файлу, що завантажувати, Photo)]."""
    texts, photos = [], []
    for m in msgs:
        rich = getattr(m, "rich_message", None)
        if rich:
            if rich.part:  # довгий пост приходить обрізаним — просимо повний
                full = await client(functions.messages.GetRichMessageRequest(channel, m.id))
                rich = next((x.rich_message for x in full.messages if getattr(x, "rich_message", None)), rich)
            text, ents, pics = flatten_rich(rich)
            texts.append((m, text, ents))
            photos += [(f"{m.id}_{i}", p, p) for i, p in enumerate(pics, 1)]
        else:
            if m.message:
                texts.append((m, m.message, m.entities))
            if isinstance(m.media, types.MessageMediaPhoto):
                photos.append((str(m.id), m, m.photo))
    return texts, photos


def pick_thumb(photo):
    # Найбільший розмір, не ширший за 800px — для сітки цього досить
    sizes = [s for s in photo.sizes if isinstance(s, (types.PhotoSize, types.PhotoSizeProgressive))]
    small = [s for s in sizes if max(s.w, s.h) <= 800]
    # Telethon мовчки пропускає PhotoSizeProgressive, якщо передати сам розмір, тож віддаємо його літеру
    return max(small or sizes, key=lambda s: s.w * s.h).type


async def resolve_channel(client, ref):
    ref = ref.strip().lstrip("@")
    if re.fullmatch(r"-?\d+", ref):
        want = int(ref)
        async for d in client.iter_dialogs():
            if d.is_channel and want in (d.id, d.entity.id):
                return d.entity
        sys.exit(f"Канал {ref} не знайдено серед ваших чатів")
    return await client.get_entity(ref)


async def main():
    client = TelegramClient(StringSession(os.environ["TG_SESSION"]),
                            int(os.environ["TG_API_ID"]), os.environ["TG_API_HASH"])
    await client.connect()
    if not await client.is_user_authorized():
        sys.exit("Сесія недійсна — запустіть login.py ще раз")
    channel = await resolve_channel(client, os.environ["TG_CHANNEL"])
    # Аватарка каналу — логотип у шапці каталогу
    await client.download_profile_photo(channel, file=str(HERE / "logo.jpg"), download_big=True)

    # Альбом = кілька повідомлень з однаковим grouped_id
    groups = {}
    async for m in client.iter_messages(channel):
        if not isinstance(m, types.Message):
            continue
        key = ("g", m.grouped_id) if m.grouped_id else ("m", m.id)
        groups.setdefault(key, []).append(m)

    items, updates = [], []
    for msgs in groups.values():
        msgs.sort(key=lambda m: m.id)
        texts, photos = await read_group(client, channel, msgs)
        texted = next((t for t in texts if "ПРИДБАТИ" in t[1]), None)
        item = parse_post(texted[1], texted[2]) if texted else None
        if not item or not photos or item["price"] is None:
            # Не окрема фігурка. Можливо, це пост «ОНОВЛЕННЯ» — загальне фото нової поставки
            # (у ньому теж буває кнопка ПРИДБАТИ, але немає ціни «… грн»)
            upd = next((t for t in texts if UPDATE_WORD in t[1].upper()), None)
            if upd:
                photo = PHOTOS / f"upd_{msgs[0].id}.jpg"
                if photos and not photo.exists():
                    await client.download_media(photos[0][1], file=str(photo), thumb=pick_thumb(photos[0][2]))
                updates.append({"id": msgs[0].id, "date": upd[0].date.astimezone(ZoneInfo("Europe/Kyiv")).strftime("%Y-%m-%d"),
                                "text": upd[1].strip()[:900], "photo": f"photos/{photo.name}" if photos else ""})
            continue
        item = {"id": msgs[0].id, "date": texted[0].date.astimezone(ZoneInfo("Europe/Kyiv")).strftime("%Y-%m-%d"), **item, "photos": []}
        for name, media, photo in photos:
            full, thumb = PHOTOS / f"{name}.jpg", PHOTOS / f"{name}_thumb.jpg"
            if not full.exists():
                await client.download_media(media, file=str(full))
            if not thumb.exists():
                await client.download_media(media, file=str(thumb), thumb=pick_thumb(photo))
            item["photos"].append({"full": f"photos/{full.name}", "thumb": f"photos/{thumb.name}"})
        items.append(item)
    await client.disconnect()
    items.sort(key=lambda x: -x["id"])
    updates.sort(key=lambda x: -x["id"])

    # Захист: якщо раптом прийшло набагато менше постів (збій Telegram), нічого не стираємо
    old = []
    if DATA.exists():
        old = json.loads(DATA.read_text(encoding="utf-8").removeprefix("window.CATALOG=").rstrip().rstrip(";"))
    if old and len(items) < len(old) * 0.5 and not os.environ.get("FORCE"):
        sys.exit(f"Отримано лише {len(items)} позицій замість {len(old)} — зупиняюсь про всяк випадок")

    used = {Path(p[k]).name for it in items for p in it["photos"] for k in ("full", "thumb")}
    used |= {Path(u["photo"]).name for u in updates if u["photo"]}
    for f in PHOTOS.glob("*.jpg"):
        if f.name not in used:
            f.unlink()

    old_ids, new_ids = {x["id"] for x in old}, {x["id"] for x in items}
    data = json.dumps(items, ensure_ascii=False, separators=(",", ":"))
    DATA.write_text(f"window.CATALOG={data};\n", encoding="utf-8")
    upd = json.dumps(updates, ensure_ascii=False, separators=(",", ":"))
    UPDATES.write_text(f"window.UPDATES={upd};\n", encoding="utf-8")
    print(f"Позицій: {len(items)} (нових {len(new_ids - old_ids)}, прибрано {len(old_ids - new_ids)}); "
          f"постів «{UPDATE_WORD}»: {len(updates)}")


if __name__ == "__main__":
    PHOTOS.mkdir(exist_ok=True)
    asyncio.run(main())
