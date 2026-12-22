"""把 MSN 的 XML 對話匯入 sqlite。重跑不會重複。

    msn-memories import <資料夾> <輸出.db>

畫面只印統計數字；出錯的檔案以編號表示，不印檔名或內容。
"""
import argparse
import collections
import contextlib
import datetime
import hashlib
import os
import re
import sqlite3
import sys
import xml.etree.ElementTree as ET

MERGE_GAP = 12 * 3600   # 間隔多久以內算同一段對話（秒）
MAX_MESSAGES = 80       # 一段最多幾則，超過就從間隔最大的地方切開

URL = re.compile(r"https?://([^/\s?#]+)", re.I)
SPAM_TEXT = re.compile(r"is this your (foto|photo)|把你從MSN好友中刪除|誰.{0,4}刪除了你|团购|[?&]ad=\d+", re.I)

SCHEMA = """
CREATE TABLE IF NOT EXISTS source_files (
    id INTEGER PRIMARY KEY, stem TEXT NOT NULL UNIQUE, sha256 TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL UNIQUE REFERENCES source_files(id),
    display_name TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL, utc TEXT NOT NULL, local TEXT NOT NULL,
    sender_name TEXT, direction TEXT, text TEXT NOT NULL,
    is_group INTEGER NOT NULL, spam INTEGER NOT NULL DEFAULT 0, segment_id INTEGER);
CREATE INDEX IF NOT EXISTS messages_local ON messages(local);
CREATE INDEX IF NOT EXISTS messages_segment ON messages(segment_id);
CREATE TABLE IF NOT EXISTS message_sources (
    message_id INTEGER NOT NULL REFERENCES messages(id),
    contact_id INTEGER NOT NULL REFERENCES contacts(id),
    session_id INTEGER, position INTEGER NOT NULL,
    PRIMARY KEY (message_id, contact_id));
CREATE TABLE IF NOT EXISTS aliases (
    owner TEXT NOT NULL, contact_id INTEGER REFERENCES contacts(id), name TEXT NOT NULL,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY, contact_id INTEGER NOT NULL REFERENCES contacts(id),
    start_local TEXT NOT NULL, end_local TEXT NOT NULL,
    message_count INTEGER NOT NULL, is_group INTEGER NOT NULL);
"""

Entry = collections.namedtuple("Entry", "kind utc sender receivers text session position")


def parse_utc(text):
    for pattern in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return datetime.datetime.strptime(text or "", pattern)
        except ValueError:
            pass
    return None


def read_file(path, stats):
    entries = []
    for position, node in enumerate(ET.parse(path).getroot()):
        utc = parse_utc(node.get("DateTime"))
        if utc is None:
            stats["沒有標準時間而略過"] += 1
            continue
        sender = node.find("From/User")
        if sender is None:
            sender = node.find("User")
        body = node.find("Text")
        session = node.get("SessionID") or ""
        entries.append(Entry(
            node.tag, utc, sender.get("FriendlyName") if sender is not None else None,
            [u.get("FriendlyName") for u in node.findall("To/User")],
            "".join(body.itertext()) if body is not None else "",
            int(session) if session.isdigit() else None, position))
    return entries


def find_my_names(files):
    """找出我用過的暱稱。

    一對一對話必有一方是我，朋友的暱稱通常只在自己的檔案出現，我的會跨檔案。
    先取跨最多檔案的暱稱，再用「我不會跟自己對話」排除對方，逐步推到其餘暱稱。
    """
    pairs = collections.Counter()
    for index, entries in files.items():
        for e in entries:
            if e.kind == "Message" and e.sender and len(e.receivers) == 1 and e.receivers[0]:
                if e.sender != e.receivers[0]:
                    pairs[(index, frozenset((e.sender, e.receivers[0])))] += 1
    mine, theirs = set(), collections.defaultdict(set)
    while True:
        changed = False
        for index, pair in pairs:
            for name in pair:
                other = next(iter(pair - {name}))
                if name in mine and other not in mine and other not in theirs[index]:
                    theirs[index].add(other)
                    changed = True
        everyone = set().union(*theirs.values()) if theirs else set()
        # 同一個檔案裡，對方已經確定，另一邊就是我。
        for index, pair in pairs:
            known = pair & theirs[index]
            rest = pair - known
            if len(known) == 1 and not rest & mine and not rest & everyone:
                mine |= rest
                changed = True
        if changed:
            continue
        spread = collections.defaultdict(set)
        for index, pair in pairs:
            if not pair & mine:
                for name in pair - everyone:
                    spread[name].add(index)
        best = max(spread, key=lambda n: (len(spread[n]), n), default=None)
        if best is None or len(spread[best]) < 2:
            return mine
        mine.add(best)


def split_long(rows):
    """rows 是 (id, 時間)；太長就從後半段間隔最大的地方切開。"""
    while len(rows) > MAX_MESSAGES:
        gaps = [(rows[i][1] - rows[i - 1][1], i) for i in range(MAX_MESSAGES // 2, MAX_MESSAGES + 1)]
        cut = max(gaps)[1]
        yield rows[:cut]
        rows = rows[cut:]
    yield rows


def mark_spam(db):
    db.execute("UPDATE messages SET spam = 0")
    senders, found = collections.defaultdict(set), []
    rows = db.execute("""SELECT m.id, m.text, MIN(s.contact_id) FROM messages m
        JOIN message_sources s ON s.message_id = m.id
        WHERE m.kind = 'Message' AND m.direction != 'me' AND m.is_group = 0 GROUP BY m.id""").fetchall()
    for mid, text, _ in rows:
        if URL.search(text) and SPAM_TEXT.search(text):
            found.append(mid)
    # 同一句帶連結的話從不同人傳來，也當成垃圾訊息。
    for mid, text, contact in rows:
        if URL.search(text):
            senders[re.sub(r"\d+", "0", text)].add(contact)
    for mid, text, _ in rows:
        if len(senders.get(re.sub(r"\d+", "0", text), ())) > 1:
            found.append(mid)
    db.executemany("UPDATE messages SET spam = 1 WHERE id = ?", [(m,) for m in set(found)])


def build_segments(db, offset):
    db.execute("UPDATE messages SET segment_id = NULL")
    db.execute("DELETE FROM segments")
    # 多人對話會存在好幾個檔案，只算在最前面的那個聯絡人底下。
    rows = db.execute("""SELECT MIN(s.contact_id), m.is_group, m.id, m.utc, m.local, MIN(s.position)
        FROM messages m JOIN message_sources s ON s.message_id = m.id
        WHERE m.kind = 'Message' AND m.spam = 0 GROUP BY m.id
        ORDER BY 1, 2, m.utc, 6""").fetchall()
    groups, last = [], None
    for contact, is_group, mid, utc, local, _ in rows:
        when = datetime.datetime.fromisoformat(utc)
        if last is None or last[:2] != (contact, is_group) or (when - last[2]).total_seconds() > MERGE_GAP:
            groups.append((contact, is_group, []))
        groups[-1][2].append((mid, when))
        last = (contact, is_group, when)
    for contact, is_group, members in groups:
        for part in split_long(members):
            first, final = ((w + offset).isoformat(sep=" ", timespec="seconds") for w in (part[0][1], part[-1][1]))
            sid = db.execute("INSERT INTO segments (contact_id, start_local, end_local, message_count, is_group)"
                             " VALUES (?, ?, ?, ?, ?)", (contact, first, final, len(part), is_group)).lastrowid
            db.executemany("UPDATE messages SET segment_id = ? WHERE id = ?", [(sid, m) for m, _ in part])


def build_aliases(db):
    db.execute("DELETE FROM aliases")
    db.execute("""INSERT INTO aliases SELECT 'me', NULL, sender_name, MIN(local), MAX(local)
        FROM messages WHERE direction = 'me' GROUP BY sender_name""")
    db.execute("""INSERT INTO aliases SELECT 'contact', s.contact_id, m.sender_name, MIN(m.local), MAX(m.local)
        FROM messages m JOIN message_sources s ON s.message_id = m.id
        WHERE m.direction = 'them' AND m.is_group = 0 GROUP BY s.contact_id, m.sender_name""")
    # 顯示名稱先用最近的暱稱；你改過的不會被蓋掉。
    db.execute("""UPDATE contacts SET display_name = (SELECT name FROM aliases a
        WHERE a.contact_id = contacts.id ORDER BY last_seen DESC, name LIMIT 1)
        WHERE display_name IS NULL""")


def import_folder(folder, db, utc_offset=8):
    offset = datetime.timedelta(hours=utc_offset)
    stats = collections.Counter()
    paths = sorted(os.path.join(d, f) for d, _, names in os.walk(folder)
                   for f in names if f.lower().endswith(".xml"))
    files = {}
    for number, path in enumerate(paths, 1):
        try:
            files[path] = read_file(path, stats)
        except (ET.ParseError, OSError, ValueError, LookupError) as e:
            stats["讀取失敗的檔案"] += 1
            print("  第 %d 個檔案讀取失敗（%s）" % (number, type(e).__name__))
    mine = find_my_names(files)

    db.executescript(SCHEMA)
    for path, entries in files.items():
        stats["檔案"] += 1
        stem = os.path.splitext(os.path.basename(path))[0]
        with open(path, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()
        db.execute("INSERT INTO source_files (stem, sha256) VALUES (?, ?)"
                   " ON CONFLICT(stem) DO UPDATE SET sha256 = excluded.sha256", (stem, digest))
        fid = db.execute("SELECT id FROM source_files WHERE stem = ?", (stem,)).fetchone()[0]
        db.execute("INSERT OR IGNORE INTO contacts (file_id) VALUES (?)", (fid,))
        cid = db.execute("SELECT id FROM contacts WHERE file_id = ?", (fid,)).fetchone()[0]
        repeats = collections.Counter()
        for e in entries:
            stats["XML 紀錄"] += 1
            is_group = len(e.receivers) > 1
            same = (e.kind, e.utc, e.sender, e.text)
            repeats[same] += 1
            # 只有多人對話會跨檔案重複；一對一的 key 加上聯絡人，避免誤併。
            scope = "group" if is_group or e.kind != "Message" else stem
            key = hashlib.sha256(repr((scope, repeats[same]) + same).encode("utf-8")).hexdigest()
            if e.kind != "Message":
                direction = None
            elif e.sender in mine:
                direction = "me"
            elif is_group or (e.receivers and e.receivers[0] in mine):
                direction = "them"
            else:
                direction = "unknown"
            db.execute("INSERT INTO messages (key, kind, utc, local, sender_name, direction, text, is_group)"
                       " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                       " ON CONFLICT(key) DO UPDATE SET direction = excluded.direction, local = excluded.local",
                       (key, e.kind, e.utc.isoformat(sep=" ", timespec="milliseconds"),
                        (e.utc + offset).isoformat(sep=" ", timespec="milliseconds"),
                        e.sender, direction, e.text, is_group))
            mid = db.execute("SELECT id FROM messages WHERE key = ?", (key,)).fetchone()[0]
            db.execute("INSERT OR REPLACE INTO message_sources VALUES (?, ?, ?, ?)",
                       (mid, cid, e.session, e.position))
    mark_spam(db)
    build_segments(db, offset)
    build_aliases(db)
    stats["我用過的暱稱"] = len(mine)
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(prog="msn-memories import", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", help="放 XML 的資料夾，會往下找所有子資料夾")
    ap.add_argument("db", help="要寫入的 sqlite 檔")
    ap.add_argument("--utc-offset", type=float, default=8, help="當地時間比 UTC 快幾小時（預設 8，台灣）")
    args = ap.parse_args(argv)
    if not os.path.isdir(args.folder):
        sys.exit("找不到資料夾")
    with contextlib.closing(sqlite3.connect(args.db)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        stats = import_folder(args.folder, db, args.utc_offset)
        for label in ("檔案", "讀取失敗的檔案", "XML 紀錄", "沒有標準時間而略過", "我用過的暱稱"):
            print("%s：%d" % (label, stats[label]))
        for label, sql in (
                ("資料庫裡的紀錄（多人對話已去重）", "SELECT COUNT(*) FROM messages"),
                ("其中訊息", "SELECT COUNT(*) FROM messages WHERE kind = 'Message'"),
                ("認不出誰說的", "SELECT COUNT(*) FROM messages WHERE direction = 'unknown'"),
                ("垃圾訊息", "SELECT COUNT(*) FROM messages WHERE spam = 1"),
                ("對話段落", "SELECT COUNT(*) FROM segments"),
                ("5 則以上的段落", "SELECT COUNT(*) FROM segments WHERE message_count >= 5")):
            print("%s：%d" % (label, db.execute(sql).fetchone()[0]))
    os.chmod(args.db, 0o600)

