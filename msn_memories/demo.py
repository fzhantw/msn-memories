"""用虛構的對話試玩，不需要 MSN 紀錄，也不需要模型。

    msn-memories demo

會在 demo-output 產生幾個 MSN 格式的 XML，匯入成 demo.db，再打開 dashboard。
人物、對話和事件全部是編的；事件是手寫的，不是模型跑出來的。想看模型的表現，再執行：

    msn-memories analyze demo-output/demo.db --models gemma4:26b
"""
import argparse
import contextlib
import datetime
import os
import sqlite3
import xml.etree.ElementTree as ET

from . import analyzer, dashboard, importer

MODEL = "示範（手寫的事件）"
UTC_OFFSET = datetime.timedelta(hours=8)

# 我在 2011 年 2 月換過暱稱，程式要能認出兩個都是我。
MY_NAMES = [("2010-01-01", "小光 (*) 期中加油"), ("2011-02-01", "小光 // 等春天")]
FRIENDS = {   # 代號: (檔名, [(從哪天起, 暱稱)])
    "魚": ("demo_fish1000000001", [("2010-01-01", "小魚~"), ("2011-01-10", "小魚 ♪ 晴天")]),
    "凱": ("demo_kai1000000002", [("2010-01-01", "阿凱 [掛網中]")]),
    "莫": ("demo_momo1000000003", [("2010-01-01", "Momo 學姊")]),
    "頭": ("demo_head1000000004", [("2010-01-01", "大頭 = =\"")]),
    "薇": ("demo_vivi1000000005", [("2010-01-01", "薇薇 @台中")]),
}

BIG, SMALL = "重要", "日常"


def ev(title, summary, importance, states, subject, progress, evidence, people=(), certainty="明講"):
    return {"title": title, "summary": summary, "importance": importance, "states": states, "subject": subject,
            "progress": progress, "certainty": certainty, "evidence": evidence, "people": list(people)}


# (跟誰, 開始時間, 對話, 事件)。「>」是我說的，「<」是對方說的；多人對話寫說話者的代號。
TALKS = [
    ("凱", "2010-09-13 21:10", """
        < 你行李搬完沒
        > 剛搬完 累死 我住 B 棟三樓
        < 真假 我在你樓上欸
        > 那以後宵夜有人陪了 XD
        """, [ev("搬進宿舍，阿凱住樓上", "開學前搬進宿舍 B 棟三樓，發現阿凱就住樓上。", BIG, ["友誼", "其他"], "我", "已發生", [2, 3])]),
    ("莫", "2010-09-20 20:32", """
        < 學弟 你填了攝影社的入社單對吧
        > 對 可是我只有一台傻瓜相機 可以嗎
        < 可以啊 社上有單眼可以借
        < 禮拜三晚上七點社課 別遲到喔
        > 好! 謝謝學姊
        """, [ev("加入攝影社", "填了入社單，只有傻瓜相機，學姊說社上可以借單眼。", BIG, ["社團"], "我", "已發生", [1, 2, 3])]),
    ("頭", "2010-09-28 23:41", """
        < 微積分作業第五題你會嗎
        > 不會 我連第三題都卡住
        < 那明天圖書館一起寫
        > 好 十點門口
        """, [ev("約去圖書館寫微積分作業", "兩個人都卡在微積分作業，約隔天十點在圖書館一起寫。", SMALL, ["課業"], "我", "打算", [1, 2, 3, 4])]),
    ("魚", "2010-10-06 22:15", """
        < 請問是今天社課坐我旁邊的同學嗎
        > 對! 你怎麼有我的 msn
        < 跟學姊要的 你的筆掉在我這邊
        > 啊 難怪找不到 謝謝你
        < 下禮拜拿給你~
        """, [ev("因為一枝筆認識小魚", "社課時筆掉在小魚那邊，小魚向學姊要了帳號來聯絡。", BIG, ["社團", "友誼"], "我", "已發生", [1, 3, 5])]),
    ("凱", "2010-10-19 00:22", """
        > 你睡了嗎
        < 還沒 在打副本
        > 我去麵包店應徵了 老闆說下禮拜開始上班
        < 哇 那有免費麵包嗎
        > 剩下的可以帶走 XD
        """, [ev("應徵上麵包店打工", "應徵麵包店，下週開始上班，賣剩的麵包可以帶走。", BIG, ["工作"], "我", "打算", [3, 5])]),
    ("魚", "2010-10-30 23:08", """
        > 今天外拍的照片你洗出來了嗎
        < 還沒 不過有一張把你拍得很好笑
        > 不准給別人看!!
        < 那你要請我喝飲料
        > 成交 = =
        """, [ev("跟小魚一起參加社團外拍", "外拍後互相鬧對方，欠小魚一杯飲料。", SMALL, ["社團", "曖昧戀愛"], "我", "已發生", [1, 2, 5], (), "推測")]),
    ("頭", "2010-11-10 19:55", """
        < 期中考成績出來了
        > 我不敢看 你先說
        < 我 41...
        > 我 63 差點被當
        < 好 我要認真了 真的
        """, [ev("微積分期中考 63 分", "期中考拿 63 分，差點不及格。", BIG, ["課業"], "我", "已發生", [1, 4]),
              ev("大頭期中考 41 分", "大頭期中考只有 41 分，說要開始認真。", BIG, ["課業"], "對方", "已發生", [3, 5])]),
    ("薇", "2010-11-21 21:30", """
        < 欸 我跟他分手了
        > 蛤 什麼時候
        < 昨天 他說距離太遠
        > 你還好嗎 要不要打給你
        < 好 等我一下
        """, [ev("薇薇和男友分手", "薇薇說前一天分手，原因是距離太遠，後來通了電話。", BIG, ["曖昧戀愛"], "對方", "已發生", [1, 3, 5])]),
    ("魚", "2010-12-05 23:47", """
        < 今天謝謝你陪我走回宿舍
        > 不會啊 剛好順路
        < 你宿舍明明在反方向 XD
        > ...被發現了
        < 笨蛋 晚安 :)
        > 晚安~
        """, [ev("繞遠路陪小魚走回宿舍", "說是順路，被小魚拆穿宿舍其實在反方向。", BIG, ["曖昧戀愛"], "我", "已發生", [1, 2, 3, 4])]),
    (("莫", "魚"), "2010-12-15 20:03", """
        莫: 期末成果展的場地借到了 一月七號
        魚: 耶! 我可以做海報
        > 我可以顧場 但禮拜五要打工
        莫: 那你顧禮拜四 我排一下班表
        """, [ev("準備攝影社成果展", "社團借到場地，小魚做海報，自己負責週四顧場。", SMALL, ["社團"], "我", "打算", [1, 2, 3, 4], ("小魚",))]),
    ("凱", "2010-12-31 23:20", """
        < 你在哪 人好多
        > 我在河堤這邊 有看到煙火的位置
        < 你跟誰
        > ...小魚
        < 喔~~~~~ 那我不去了 新年快樂
        > 欸不是啦
        """, [ev("和小魚一起跨年", "在河堤看跨年煙火，阿凱知道後識相地不來了。", BIG, ["曖昧戀愛"], "我", "進行中", [2, 4, 5])]),
    ("莫", "2011-01-08 00:12", """
        < 今天來了八十幾個人耶
        > 真的假的 我收簽到簿的時候沒數
        < 你那張夜景有人問能不能買
        > !!!!! 誰啊
        < 不告訴你 下學期當幹部我就說
        """, [ev("攝影社成果展有八十幾人", "成果展順利結束，自己拍的夜景有人想買。", BIG, ["社團"], "我", "已發生", [1, 3])]),
    ("頭", "2011-01-19 18:26", """
        < 我微積分過了!!! 60 分整
        > 老師佛心來著 恭喜
        < 你勒
        > 78 寒假可以安心睡覺了
        """, [ev("微積分低空飛過", "大頭微積分剛好 60 分及格。", BIG, ["課業"], "對方", "已發生", [1]),
              ev("微積分 78 分過關", "期末微積分拿 78 分，放心過寒假。", SMALL, ["課業"], "我", "已發生", [4])]),
    ("魚", "2011-02-14 23:55", """
        > 我有話想跟你說
        < 嗯?
        > 我喜歡你 從你還我筆那天開始
        < 你很慢耶
        < 我等很久了
        > 所以是好的意思嗎
        < 是 笨蛋
        """, [ev("向小魚告白，在一起了", "情人節告白，小魚說等很久了，兩人開始交往。", BIG, ["曖昧戀愛"], "我", "已發生", [3, 4, 5, 7])]),
    ("凱", "2011-02-15 12:03", """
        > 我脫單了
        < 我知道 你昨天在走廊尖叫整層都聽到
        > ...
        < 恭喜啦 請客
        """, [ev("被阿凱虧脫單要請客", "在走廊尖叫被整層樓聽到，阿凱要求請客。", SMALL, ["友誼", "曖昧戀愛"], "我", "已發生", [1, 2, 4])]),
    ("莫", "2011-03-02 21:18", """
        < 投票結果出來了 你當選下一屆活動長
        > 我以為會是小魚
        < 她投你啊 XD
        > 好吧 我會努力的
        """, [ev("當選攝影社活動長", "社內投票選上下一屆活動長，小魚也投給他。", BIG, ["社團"], "我", "已發生", [1, 4], ("小魚",))]),
    ("薇", "2011-03-20 22:40", """
        < 我決定要轉學考了
        > 考哪裡
        < 台北 想念中文系
        > 那以後可以常見面了! 加油
        < 七月考 祝我好運
        """, [ev("薇薇決定報考轉學考", "薇薇想轉到台北念中文系，七月考試。", BIG, ["課業"], "對方", "打算", [1, 3, 5])]),
    ("魚", "2011-04-11 01:05", """
        < 你最近都在打工跟社團
        > 對不起 活動長事情比想像中多
        < 我不是要你道歉 我是想你
        > 這禮拜六整天都給你 我請假
        < 說好了喔
        """, [ev("因為太忙被小魚念", "打工和社團太忙，答應週六請假陪小魚。", BIG, ["曖昧戀愛"], "我", "進行中", [1, 2, 3, 4])]),
    ("凱", "2011-04-26 23:33", """
        > 我跟老闆說做到月底
        < 麵包店喔 為什麼
        > 社團跟期中撞在一起 撐不住
        < 我的免費麵包...
        """, [ev("決定辭掉麵包店打工", "社團和期中考撞在一起，跟老闆說做到月底。", BIG, ["工作"], "我", "打算", [1, 3])]),
    ("凱", "2011-05-12 01:48", """
        < 你昨天是不是拿我泡麵
        > 是 我明天買還你
        < 那是最後一碗 我半夜很餓
        > 對不起啦 我買一箱
        < 好 原諒你
        """, [ev("偷吃阿凱泡麵，賠一箱", "拿了阿凱最後一碗泡麵，答應買一箱還。", SMALL, ["友誼"], "我", "打算", [1, 2, 4, 5])]),
    ("頭", "2011-05-24 20:47", """
        < 專題報告你負責哪一段
        > 前言跟資料整理 你做投影片
        < 禮拜四前要交耶
        > 今晚先開工 你開檔案
        """, [ev("和大頭分工趕專題報告", "自己寫前言和整理資料，大頭做投影片，週四前交。", SMALL, ["課業"], "我", "進行中", [1, 2, 3, 4])]),
    (("凱", "頭"), "2011-06-18 17:20", """
        頭: 最後一科考完啦!!!!
        凱: 晚上吃火鍋 我訂好了
        > 我叫小魚一起來
        頭: 又要被閃了 = =
        """, [ev("期末考完一起吃火鍋", "期末考結束，和阿凱、大頭、小魚約晚上吃火鍋。", SMALL, ["友誼"], "我", "打算", [1, 2, 3], ("小魚",))]),
    ("莫", "2011-06-26 22:09", """
        < 我禮拜五搬走 要去台北上班了
        > 這麼快 雜誌社那個嗎
        < 嗯 攝影助理 薪水很少但是我想做
        > 學姊你超強 我們幫你辦歡送會
        """, [ev("Momo 學姊畢業去雜誌社上班", "學姊畢業後要搬走，到台北的雜誌社當攝影助理。", BIG, ["工作"], "對方", "打算", [1, 3])]),
    ("薇", "2011-08-02 16:14", """
        < 上了!!!!!!!
        > 轉學考?!
        < 對 中文系 九月就去台北
        > 太好了 我請你吃飯
        """, [ev("薇薇考上轉學考", "薇薇考上台北的中文系，九月入學。", BIG, ["課業"], "對方", "已發生", [1, 3])]),
    ("魚", "2011-08-21 22:58", """
        < 交換學生的結果出來了
        > 怎麼樣
        < 上了 明年二月去京都 半年
        > 恭喜你 真的
        < 你會等我嗎
        > 我每天都會掛在線上
        """, [ev("小魚申請上京都交換學生", "小魚明年二月要去京都半年，答應每天在線上等。", BIG, ["課業", "曖昧戀愛"], "對方", "打算", [1, 3, 5, 6])]),
]
SPAM = [("頭", "2010-11-02 03:12"), ("薇", "2010-11-02 03:15")]
SPAM_TEXT = "is this your foto? http://example.com/album?id=%d"


def name_at(names, when):
    return [name for since, name in names if since <= when.strftime("%Y-%m-%d")][-1]


def build_talks():
    """回傳 [(參與的朋友, [(時間, 說話的人, 內容)])]，說話的人是代號，None 代表我。"""
    result = []
    for who, start, script, _ in TALKS:
        members = (who,) if isinstance(who, str) else who
        when, turns = datetime.datetime.fromisoformat(start), []
        for row in script.strip().splitlines():
            row = row.strip()
            if row[0] in "<>":
                speaker, text = (None if row[0] == ">" else members[0]), row[2:]
            else:
                speaker, text = row.split(": ", 1)
            turns.append((when, speaker, text))
            when += datetime.timedelta(seconds=14 + len(text) * 3)
        result.append((members, turns))
    for number, (who, start) in enumerate(SPAM, 1):
        result.append(((who,), [(datetime.datetime.fromisoformat(start), who, SPAM_TEXT % number)]))
    return sorted(result, key=lambda t: t[1][0][0])


def write_xml(folder):
    os.makedirs(folder, exist_ok=True)
    talks = build_talks()
    for code, (stem, _) in FRIENDS.items():
        root, session = ET.Element("Log"), 0
        for members, turns in talks:
            if code not in members:
                continue
            session += 1
            for when, speaker, text in turns:
                def nick(person):
                    return name_at(MY_NAMES if person is None else FRIENDS[person][1], when)

                clock = "%s %d:%s" % ("上午" if when.hour < 12 else "下午", when.hour % 12 or 12, when.strftime("%M:%S"))
                node = ET.SubElement(root, "Message", {
                    "Date": "%d/%d/%d" % (when.year, when.month, when.day), "Time": clock,
                    "DateTime": (when - UTC_OFFSET).strftime("%Y-%m-%dT%H:%M:%S.000Z"), "SessionID": str(session)})
                ET.SubElement(ET.SubElement(node, "From"), "User", FriendlyName=nick(speaker))
                to = ET.SubElement(node, "To")
                for person in (None,) + members:
                    if person != speaker:
                        ET.SubElement(to, "User", FriendlyName=nick(person))
                ET.SubElement(node, "Text", Style="font-family:新細明體; color:#000000; ").text = text
        root.set("FirstSessionID", "1")
        root.set("LastSessionID", str(session))
        ET.ElementTree(root).write(os.path.join(folder, stem + ".xml"), encoding="utf-8", xml_declaration=True)


def add_events(db):
    """把手寫的事件當成一次分析結果存進去；已經有就不重做。"""
    if db.execute("SELECT 1 FROM runs WHERE model = ?", (MODEL,)).fetchone():
        return
    run_id = db.execute("INSERT INTO runs (model, prompt_version, started) VALUES (?, '示範', ?)",
                        (MODEL, datetime.datetime.now().isoformat(timespec="seconds"))).lastrowid
    db.commit()
    events = {start + ":00": found for _, start, _, found in TALKS}
    for segment in analyzer.load_segments(db):
        analyzer.save(db, run_id, segment, "ok", 0, events[segment.start], 0)


def build(folder):
    """在 folder 產生 XML 和 demo.db，回傳資料庫的路徑。"""
    write_xml(os.path.join(folder, "xml"))
    path = os.path.join(folder, "demo.db")
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        importer.import_folder(os.path.join(folder, "xml"), db)
        analyzer.prepare(db)
        add_events(db)
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(prog="msn-memories demo", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="demo-output", help="放示範資料的資料夾（預設：%(default)s）")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-open", action="store_true", help="不要自動開瀏覽器")
    ap.add_argument("--no-serve", action="store_true", help="只產生資料，不開 dashboard")
    args = ap.parse_args(argv)
    path = build(args.out)
    print("示範資料：%s" % path)
    if not args.no_serve:
        dashboard.main([path, "--port", str(args.port)] + ["--no-open"] * args.no_open)
