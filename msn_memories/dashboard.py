"""在瀏覽器看分析結果，也可以翻看跟每個人的完整對話。只有這台電腦連得到，不載入任何外部資源。

    msn-memories dashboard my.db

按 Ctrl+C 結束。
"""
import argparse
import contextlib
import json
import os
import secrets
import sqlite3
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import analyzer as analyze

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard.html")
SCHEMA = """
CREATE TABLE IF NOT EXISTS reviews (
    event_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
    verdict TEXT NOT NULL CHECK (verdict IN ('ok', 'wrong')));
"""


def open_db(path):
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def rows(db, sql, *args):
    return [dict(r) for r in db.execute(sql, args)]


def overview(db, run_id):
    runs = rows(db, """SELECT r.id, r.model, r.prompt_version, COUNT(s.segment_key) AS done
        FROM runs r LEFT JOIN segment_results s ON s.run_id = r.id AND s.status = 'ok'
        GROUP BY r.id ORDER BY r.started DESC, r.id DESC""")
    if run_id is None:
        run_id = next((r["id"] for r in runs if r["done"]), None)
    events = rows(db, """SELECT e.id, e.contact_id, e.title, e.summary, e.importance, e.subject, e.progress,
            e.certainty, e.start_local AS start, v.verdict
        FROM events e LEFT JOIN reviews v ON v.event_id = e.id WHERE e.run_id = ? ORDER BY e.start_local, e.id""", run_id)
    by_id = {e["id"]: e for e in events}
    for e in events:
        e.update(states=[], people=[])
    for table, column, field in (("event_states", "state", "states"), ("event_people", "name", "people")):
        for r in db.execute("SELECT t.event_id, t.%s FROM %s t JOIN events e ON e.id = t.event_id"
                            " WHERE e.run_id = ?" % (column, table), (run_id,)):
            by_id[r[0]][field].append(r[1])
    return {
        "run": run_id, "runs": runs, "events": events, "states": analyze.STATES,
        "segments": db.execute("SELECT COUNT(*) FROM segments").fetchone()[0],
        "contacts": rows(db, """SELECT c.id, c.display_name AS name, f.stem AS account
            FROM contacts c JOIN source_files f ON f.id = c.file_id"""),
        # 只算一對一，多人對話分不出是跟誰聊。
        "messages": rows(db, """SELECT s.contact_id, substr(m.local, 1, 7) AS month, COUNT(*) AS count
            FROM messages m JOIN message_sources s ON s.message_id = m.id
            WHERE m.kind = 'Message' AND m.spam = 0 AND m.is_group = 0 GROUP BY 1, 2"""),
    }


def conversation(db, event_id):
    return rows(db, """SELECT m.id, m.local, m.direction, m.sender_name AS sender, m.is_group, m.text,
            m.id IN (SELECT message_id FROM event_evidence WHERE event_id = :id) AS cited
        FROM messages m JOIN message_sources s ON s.message_id = m.id
        WHERE m.segment_id = (SELECT x.segment_id FROM event_evidence v JOIN messages x ON x.id = v.message_id
                              WHERE v.event_id = :id LIMIT 1)
        GROUP BY m.id ORDER BY m.utc, MIN(s.position)""".replace(":id", "?1"), event_id)


def chat(db, contact_id, run_id):
    """跟一個人的所有對話，以及每件事從哪一則訊息開始。"""
    return {
        "messages": rows(db, """SELECT m.id, m.kind, m.local, m.direction, m.sender_name AS sender, m.is_group,
                m.spam, m.text
            FROM messages m JOIN message_sources s ON s.message_id = m.id
            WHERE s.contact_id = ? ORDER BY m.utc, s.position""", contact_id),
        "events": rows(db, """SELECT v.event_id AS id, MIN(v.message_id) AS message
            FROM event_evidence v JOIN events e ON e.id = v.event_id
            JOIN message_sources s ON s.message_id = v.message_id
            WHERE e.run_id = ? AND s.contact_id = ? GROUP BY v.event_id""", run_id, contact_id),
    }


def save_review(db, body):
    if body["verdict"] is None:
        db.execute("DELETE FROM reviews WHERE event_id = ?", (int(body["id"]),))
    else:
        db.execute("INSERT OR REPLACE INTO reviews VALUES (?, ?)", (int(body["id"]), body["verdict"]))


def rename_contact(db, body):
    name = body["name"].strip()
    if not name:
        raise ValueError("名字不能空白")
    db.execute("UPDATE contacts SET display_name = ? WHERE id = ?", (name[:100], int(body["id"])))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body, kind="application/json", nonce=None):
        data = body.encode("utf-8") if isinstance(body, str) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        source = "'nonce-%s'" % nonce if nonce else "'none'"
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src %s; style-src %s; connect-src 'self';"
                         " base-uri 'none'; form-action 'none'; frame-ancestors 'none'" % (source, source))
        self.end_headers()
        self.wfile.write(data)

    def handle_request(self, action):
        # 擋掉其他網站借瀏覽器連進來讀資料。
        host = "127.0.0.1:%d" % self.server.server_port
        if self.headers.get("Host") != host or self.headers.get("Origin", "http://" + host) != "http://" + host:
            return self.reply(403, {"error": "只能從本機的 dashboard 使用"})
        try:
            with contextlib.closing(open_db(self.server.db_path)) as db, db:
                action(db)
        except (KeyError, TypeError, ValueError, AttributeError, sqlite3.IntegrityError):
            self.reply(400, {"error": "資料格式不對"})
        except sqlite3.OperationalError:
            self.reply(503, {"error": "資料庫忙碌中，請再試一次"})

    def do_GET(self):
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}

        def action(db):
            if url.path == "/":
                nonce = secrets.token_urlsafe(16)
                with open(PAGE, encoding="utf-8") as f:
                    self.reply(200, f.read().replace("{{nonce}}", nonce), "text/html", nonce)
            elif url.path == "/api/data":
                self.reply(200, overview(db, int(query["run"]) if "run" in query else None))
            elif url.path == "/api/chat":
                self.reply(200, chat(db, int(query["contact"]), int(query["run"]) if "run" in query else None))
            elif url.path == "/api/conversation":
                self.reply(200, conversation(db, int(query["event"])))
            else:
                self.reply(404, {"error": "找不到"})

        self.handle_request(action)

    def do_POST(self):
        writes = {"/api/review": save_review, "/api/contact": rename_contact}

        def action(db):
            if self.path not in writes or self.headers.get("Content-Type") != "application/json":
                return self.reply(404, {"error": "找不到"})
            body = json.loads(self.rfile.read(min(int(self.headers["Content-Length"]), 10000)))
            writes[self.path](db, body)
            db.commit()
            self.reply(200, {"ok": True})

        self.handle_request(action)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="msn-memories dashboard", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("db")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-open", action="store_true", help="不要自動開瀏覽器")
    args = ap.parse_args(argv)
    if not os.path.isfile(args.db):
        sys.exit("找不到資料庫")
    with contextlib.closing(open_db(args.db)) as db, db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'segments'").fetchone():
            sys.exit("這個資料庫還沒匯入對話，請先執行 msn-memories import")
        analyze.prepare(db)
        db.executescript(SCHEMA)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError:
        sys.exit("連接埠 %d 已被使用，請加上 --port 換一個" % args.port)
    server.db_path = os.path.abspath(args.db)
    address = "http://127.0.0.1:%d/" % args.port
    print("Dashboard：%s（按 Ctrl+C 結束）" % address, flush=True)
    if not args.no_open:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()

