CREATE TABLE IF NOT EXISTS subs (
  user_id INTEGER PRIMARY KEY,
  name TEXT,
  all_new INTEGER DEFAULT 0,
  cats TEXT DEFAULT '[]',
  tags TEXT DEFAULT '[]',
  words TEXT DEFAULT '[]',
  updated INTEGER
);
CREATE TABLE IF NOT EXISTS seen (id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS outbox (n INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, body TEXT);
-- пости «ОНОВЛЕННЯ»
ALTER TABLE subs ADD COLUMN upd INTEGER DEFAULT 0;
CREATE TABLE IF NOT EXISTS seen_upd (id INTEGER PRIMARY KEY);
INSERT OR IGNORE INTO seen_upd (id) VALUES (0);
-- частини альбомів, які бот переробляє на пости з кнопками
CREATE TABLE IF NOT EXISTS post_parts (gid TEXT, mid INTEGER, body TEXT, PRIMARY KEY (gid, mid));
