"""用本機的 Ollama 從 sqlite 裡的對話找出事件，寫回同一個資料庫。

    msn-memories analyze my.db --models gemma4:26b

每個模型的結果分開存。中斷後重跑同一行，會從還沒分析的段落接著做。
畫面只印統計數字，不印對話或事件內容。
"""
import argparse
import collections
import contextlib
import datetime
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request

HOST = "http://127.0.0.1:11434"
PROMPT_VERSION = "3"
WHO = "台灣大學生 2010 年前後"   # 對話是誰、什麼時候的，可以用 --who 改
CONTEXT_DAYS = 7      # 附上同一人幾天內的前一段對話當線索
CONTEXT_MESSAGES = 8
MAX_TEXT = 200        # 單則訊息最多給模型看幾個字

STATES = ["工作", "曖昧戀愛", "友誼", "社團", "課業", "其他"]
SUBJECTS = ["我", "對方", "第三人"]
PROGRESS = ["打算", "進行中", "已發生"]
CERTAINTY = ["明講", "推測"]
IMPORTANCE = ["重要", "日常"]


def choice(values):
    return {"type": "string", "enum": values}


EVENT = {
    "title": {"type": "string"},
    "summary": {"type": "string"},
    "importance": choice(IMPORTANCE),
    "states": {"type": "array", "items": choice(STATES), "minItems": 1},
    "subject": choice(SUBJECTS),
    "people": {"type": "array", "items": {"type": "string"}},
    "progress": choice(PROGRESS),
    "certainty": choice(CERTAINTY),
    "evidence": {"type": "array", "items": {"type": "integer"}, "minItems": 1},
}
FORMAT = {
    "type": "object",
    "properties": {"events": {"type": "array", "items": {
        "type": "object", "properties": EVENT, "required": list(EVENT)}}},
    "required": ["events"],
}

SYSTEM = """你負責從{who}的 MSN 對話中，整理出當時的生活。對話可能有注音文、錯字、表情符號和玩笑。

要列出兩種事，用 importance 區分：
- 重要：多年後仍會記得的事，例如交往、分手、告白、吵架、和好、找到工作、正在打工、離職、當上幹部、比賽、表演、被當、考上學校、休學、搬家。別人發生這些事也算重要。
- 日常：看得出當時在做什麼、跟誰有往來的具體小事，例如修哪門課、趕作業、社團練習、一起打球、請對方幫忙。

不要列的：
- 寒暄、問在不在、斷線、傳檔案，或內容太少而看不出在說什麼的對話，回傳空的 events。
- 開玩笑、反話和假設的話。
- 同一件事只列一次，不要把一件事拆成好幾個。

欄位：
- title：二十字以內，用台灣繁體中文，看標題就知道是什麼事。
- summary：一到兩句話，只寫對話裡有的內容，不要補充或猜測細節；看不懂的錯字就略過，不要硬解釋。
- importance：「重要」或「日常」。都不像上面的例子才填「日常」。
- states：可複選。
  - 工作：打工、家教、實習、面試、離職。
  - 曖昧戀愛：喜歡、曖昧、告白、交往、分手，不管主角是誰。別人的戀情也選這個，不要選友誼。
  - 友誼：朋友之間的吵架、和好、互相陪伴或幫了大忙。
  - 社團：社團、系學會、校隊、宿營、比賽和表演。
  - 課業：考試、報告、被當、選課、轉學考、升學、休學。
  - 其他：以上都不合適才選。
- subject：這件事發生在誰身上。「我」、「對方」，或對話提到的「第三人」。我說起家人或朋友的事，主角是第三人，不是我。兩人共同的事填「我」。對方說自己的事，主角是「對方」，不要因為對方的句子裡有「我」就填「我」。
- people：事件牽涉到的其他人，照對話內容裡的稱呼寫，不要抄說話者的 MSN 暱稱；沒有就給空陣列。
- progress：以對話當時來看。還沒做的填「打算」，就算已經決定或約好了也一樣；正在持續的狀態，例如目前在打工，填「進行中」；已經結束或發生的填「已發生」。
- certainty：對話直接說出來的填「明講」；從語氣或線索判斷的填「推測」。
- evidence：支持這件事的訊息編號，只能用方括號裡的數字。

「前文」只用來幫助理解，不要從前文找事件。只輸出 JSON。"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY, model TEXT NOT NULL, prompt_version TEXT NOT NULL, started TEXT NOT NULL,
    UNIQUE (model, prompt_version));
CREATE TABLE IF NOT EXISTS segment_results (
    run_id INTEGER NOT NULL REFERENCES runs(id), segment_key TEXT NOT NULL,
    status TEXT NOT NULL, seconds REAL NOT NULL, dropped INTEGER NOT NULL,
    PRIMARY KEY (run_id, segment_key));
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES runs(id), segment_key TEXT NOT NULL,
    contact_id INTEGER NOT NULL REFERENCES contacts(id), title TEXT NOT NULL, summary TEXT NOT NULL,
    importance TEXT,
    subject TEXT NOT NULL, progress TEXT NOT NULL, certainty TEXT NOT NULL,
    start_local TEXT NOT NULL, end_local TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS event_states (
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE, state TEXT NOT NULL,
    PRIMARY KEY (event_id, state));
CREATE TABLE IF NOT EXISTS event_people (
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE, name TEXT NOT NULL,
    PRIMARY KEY (event_id, name));
CREATE TABLE IF NOT EXISTS event_evidence (
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    message_id INTEGER NOT NULL REFERENCES messages(id), PRIMARY KEY (event_id, message_id));
"""

Segment = collections.namedtuple("Segment", "id key contact is_group start messages")
Message = collections.namedtuple("Message", "id local sender direction text")


class OllamaError(Exception):
    pass


def call(path, body=None, timeout=900):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(HOST + path, data=data, headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 只連本機
    try:
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise OllamaError("Ollama 回應 %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise OllamaError("連線失敗（%s）" % type(e).__name__)


def prepare(db):
    db.executescript(SCHEMA)
    if "importance" not in {c[1] for c in db.execute("PRAGMA table_info(events)")}:  # 第一版建立的表
        db.execute("ALTER TABLE events ADD COLUMN importance TEXT")


def load_segments(db):
    by_segment = collections.defaultdict(list)
    for sid, *row in db.execute("""SELECT m.segment_id, m.id, m.local, m.sender_name, m.direction, m.text
            FROM messages m JOIN message_sources s ON s.message_id = m.id
            WHERE m.segment_id IS NOT NULL GROUP BY m.id ORDER BY m.utc, MIN(s.position)"""):
        by_segment[sid].append(Message(*row))
    result = []
    for sid, contact, is_group, start in db.execute(
            "SELECT id, contact_id, is_group, start_local FROM segments ORDER BY start_local, id"):
        messages = by_segment[sid]
        # 重新匯入後段落的 id 可能改變，所以用訊息 id 組成固定的 key。
        key = "%d-%d-%d" % (messages[0].id, messages[-1].id, len(messages))
        result.append(Segment(sid, key, contact, is_group, start, messages))
    return result


def speaker(message, is_group):
    if message.direction == "me":
        return "我"
    if message.direction == "unknown":
        return "不確定"
    return (message.sender or "不明")[:20] if is_group else "對方"


def line(message, is_group):
    text = " ".join(message.text.split())
    return "%s：%s" % (speaker(message, is_group), text[:MAX_TEXT])


def build_prompt(segment, previous):
    parts = ["日期：%s" % segment.start[:16]]
    if segment.is_group:
        parts.append("這是多人對話，冒號前是說話者。只有「我：」開頭的是我說的；其他人說自己的事，主角填「對方」。")
    if previous:
        gap = datetime.datetime.fromisoformat(segment.start) - datetime.datetime.fromisoformat(
            previous.messages[-1].local)
        if gap <= datetime.timedelta(days=CONTEXT_DAYS):
            parts.append("前文（%s）：" % previous.messages[-1].local[:16])
            parts += ["- " + line(m, segment.is_group) for m in previous.messages[-CONTEXT_MESSAGES:]]
    parts.append("對話：")
    parts += ["[%d] %s" % (i, line(m, segment.is_group)) for i, m in enumerate(segment.messages, 1)]
    return "\n".join(parts)


def ask(model, prompt, seed, who=WHO):
    reply = call("/api/chat", {
        "model": model,
        "messages": [{"role": "system", "content": SYSTEM.replace("{who}", who)}, {"role": "user", "content": prompt}],
        "format": FORMAT, "think": False, "stream": False, "keep_alive": "10m",
        "options": {"temperature": 0 if seed == 1 else 0.3, "seed": seed, "num_ctx": 16384, "num_predict": 3000},
    })
    return reply.get("message", {}).get("content", "")


def check(content, count):
    """回傳 (合格的事件, 丟掉幾個)；整份格式不對就回傳 None。"""
    try:
        raw = json.loads(content)["events"]
        if not isinstance(raw, list):
            return None
    except (ValueError, KeyError, TypeError):
        return None
    good, dropped = [], 0
    for e in raw:
        try:
            evidence = sorted({n for n in e["evidence"] if type(n) is int and 1 <= n <= count})
            states = [s for s in STATES if s in e["states"]]
            valid = (evidence and states and e["title"].strip() and isinstance(e["summary"], str)
                     and e["importance"] in IMPORTANCE and e["subject"] in SUBJECTS
                     and e["progress"] in PROGRESS and e["certainty"] in CERTAINTY)
            people = sorted({p.strip() for p in e["people"] if p.strip()} - {"我", "對方"})
        except (KeyError, TypeError, AttributeError):
            valid = False
        if valid:
            good.append(dict(e, evidence=evidence, states=states, people=people))
        else:
            dropped += 1
    return good, dropped


def save(db, run_id, segment, status, seconds, events, dropped):
    with db:
        db.execute("DELETE FROM events WHERE run_id = ? AND segment_key = ?", (run_id, segment.key))
        for e in events:
            proof = [segment.messages[n - 1] for n in e["evidence"]]
            eid = db.execute(
                "INSERT INTO events (run_id, segment_key, contact_id, title, summary, importance, subject, progress,"
                " certainty, start_local, end_local) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, segment.key, segment.contact, e["title"].strip(), e["summary"].strip(), e["importance"],
                 e["subject"], e["progress"], e["certainty"], proof[0].local, proof[-1].local)).lastrowid
            db.executemany("INSERT INTO event_states VALUES (?, ?)", [(eid, s) for s in e["states"]])
            db.executemany("INSERT INTO event_people VALUES (?, ?)", [(eid, p) for p in e["people"]])
            db.executemany("INSERT INTO event_evidence VALUES (?, ?)", [(eid, m.id) for m in proof])
        db.execute("INSERT OR REPLACE INTO segment_results VALUES (?, ?, ?, ?, ?)",
                   (run_id, segment.key, status, seconds, dropped))


def clock(seconds):
    minutes = int(seconds // 60)
    return "%d 小時 %d 分" % divmod(minutes, 60) if minutes >= 60 else "%d 分 %d 秒" % (minutes, seconds % 60)


def analyze(db, model, limit=None, who=WHO):
    version = PROMPT_VERSION if who == WHO else "%s，%s" % (PROMPT_VERSION, who)  # 換了描述就分開存
    segments = load_segments(db)
    db.execute("INSERT OR IGNORE INTO runs (model, prompt_version, started) VALUES (?, ?, ?)",
               (model, version, datetime.datetime.now().isoformat(timespec="seconds")))
    db.commit()
    run_id = db.execute("SELECT id FROM runs WHERE model = ? AND prompt_version = ?",
                        (model, version)).fetchone()[0]
    done = {k for k, in db.execute(
        "SELECT segment_key FROM segment_results WHERE run_id = ? AND status = 'ok'", (run_id,))}
    todo, last = [], {}
    for s in segments:
        previous = last.get((s.contact, s.is_group))
        last[(s.contact, s.is_group)] = s
        if s.key not in done:
            todo.append((s, previous))
    if limit:
        todo = todo[:limit]
    print("\n== %s：共 %d 段，已完成 %d，這次分析 %d" % (model, len(segments), len(done), len(todo)), flush=True)

    begin = time.time()
    for number, (segment, previous) in enumerate(todo, 1):
        started, result = time.time(), None
        prompt = build_prompt(segment, previous)
        for seed in (1, 2):
            result = check(ask(model, prompt, seed, who), len(segment.messages))
            if result is not None:
                break
        events, dropped = result or ([], 0)
        save(db, run_id, segment, "failed" if result is None else "ok", time.time() - started, events, dropped)
        if number % 10 == 0 or number == len(todo):
            spent = time.time() - begin
            print("  %d/%d，已花 %s，約剩 %s" % (
                number, len(todo), clock(spent), clock(spent / number * (len(todo) - number))), flush=True)
    call("/api/generate", {"model": model, "keep_alive": 0, "stream": False})
    report(db, run_id)


def report(db, run_id):
    def one(sql):
        return db.execute(sql, (run_id,)).fetchone()[0] or 0

    ok = one("SELECT COUNT(*) FROM segment_results WHERE run_id = ? AND status = 'ok'")
    print("  完成的段落：%d，失敗：%d" % (
        ok, one("SELECT COUNT(*) FROM segment_results WHERE run_id = ? AND status = 'failed'")))
    print("  有事件的段落：%d" % one("SELECT COUNT(DISTINCT segment_key) FROM events WHERE run_id = ?"))
    print("  事件：%d，因格式或依據不合而丟掉：%d" % (
        one("SELECT COUNT(*) FROM events WHERE run_id = ?"),
        one("SELECT SUM(dropped) FROM segment_results WHERE run_id = ?")))
    print("  平均每段：%.1f 秒" % one("SELECT AVG(seconds) FROM segment_results WHERE run_id = ?"))
    for label, column in (("重要程度", "importance"), ("主角", "subject"), ("進度", "progress"), ("把握", "certainty")):
        rows = db.execute("SELECT %s, COUNT(*) FROM events WHERE run_id = ? GROUP BY 1 ORDER BY 2 DESC" % column,
                          (run_id,)).fetchall()
        print("  %s：%s" % (label, "、".join("%s %d" % r for r in rows) or "無"))
    rows = db.execute("""SELECT s.state, COUNT(*) FROM event_states s JOIN events e ON e.id = s.event_id
        WHERE e.run_id = ? GROUP BY 1 ORDER BY 2 DESC""", (run_id,)).fetchall()
    print("  狀態：%s" % ("、".join("%s %d" % r for r in rows) or "無"))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="msn-memories analyze", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("db")
    ap.add_argument("--models", nargs="+", required=True)
    ap.add_argument("--limit", type=int, help="每個模型只分析前幾段")
    ap.add_argument("--who", default=WHO, help="對話是誰、什麼時候的，會寫進提示詞（預設：%(default)s）")
    args = ap.parse_args(argv)
    if not os.path.isfile(args.db):
        sys.exit("找不到資料庫，請先執行 msn-memories import")
    if any("cloud" in m.lower() for m in args.models):
        sys.exit("這支程式只能用本機模型，不能用雲端模型")
    with contextlib.closing(sqlite3.connect(args.db)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        prepare(db)
        for model in args.models:
            try:
                analyze(db, model, args.limit, args.who)
            except OllamaError as e:
                print("  %s 中斷：%s。修好後重跑同一行，會接著做。" % (model, e))
            except KeyboardInterrupt:
                sys.exit("\n已停止。重跑同一行會接著做。")

