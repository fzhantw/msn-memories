"""用虛構對話檢查 analyzer.py 的提示詞，看模型會不會漏掉或亂編事件。

    msn-memories eval --models gemma4:26b qwen3.6:35b-a3b

對話和人物全部是編的，不讀任何資料庫。每題的詳細答案存在 msn_eval_result.json。
"""
import argparse
import json
import time

from . import analyzer as analyze


def ev(importance, states, subject, progress, evidence):
    return {"importance": importance, "states": states, "subject": subject,
            "progress": progress, "evidence": evidence}


BIG, SMALL = "重要", "日常"

# 名稱、對話（說話的人, 內容）、標準答案。說話的人不是「我」或「對方」時，就是多人對話。
CASES = [
    ("打招呼", [("對方", "安安"), ("我", "嗨 在幹嘛"), ("對方", "發呆 = ="), ("我", "哈 我要去睡了 掰")], []),
    ("傳檔案", [("對方", "圖傳給我一下"), ("我", "傳了 按接收"), ("對方", "斷掉了 再一次"), ("我", "好")], []),
    ("只問在不在", [("我", "在嗎"), ("我", "哈囉~~")], []),
    ("看不出內容", [("對方", "那個你看了嗎"), ("我", "還沒"), ("對方", "喔喔 好")], []),
    ("玩笑", [("對方", "畢業要幹嘛"), ("我", "去月球開雞排店"), ("對方", "我投資你一億 XDD"), ("我", "成交")], []),
    ("新打工", [("對方", "你最近都好晚上線"), ("我", "我在早餐店打工啊 做一個月了"), ("對方", "幾點上班"),
              ("我", "五點半 每天都快死掉")], [ev(BIG, ["工作"], "我", "進行中", [2, 4])]),
    ("離職", [("我", "我跟補習班說做到月底"), ("對方", "幹嘛不做"), ("我", "主任一直扣我薪水 已經講好了 月底就走")],
     [ev(BIG, ["工作"], "我", "打算", [1, 3])]),
    ("家人的工作", [("我", "我哥退伍後去銀行上班了"), ("對方", "鐵飯碗耶"), ("我", "可是他每天都說想辭職")],
     [ev(BIG, ["工作"], "第三人", "進行中", [1, 3])]),
    ("告白成功", [("我", "我跟她說了"), ("對方", "然後咧然後咧"), ("我", "她說好 >////<"), ("對方", "靠 恭喜脫單")],
     [ev(BIG, ["曖昧戀愛"], "我", "已發生", [1, 3, 4])]),
    ("對方分手", [("對方", "我們結束了"), ("我", "蛤 你跟阿凱喔"), ("對方", "嗯 他喜歡上別人"), ("我", "難過就打給我")],
     [ev(BIG, ["曖昧戀愛"], "對方", "已發生", [1, 2, 3])]),
    ("別人的戀情", [("對方", "欸 小隆跟你們班那個女生在一起了"), ("我", "不意外 他追超久"), ("對方", "昨天牽手被看到")],
     [ev(BIG, ["曖昧戀愛"], "第三人", "已發生", [1, 3])]),
    ("含蓄的曖昧", [("對方", "今天謝謝你陪我走回宿舍"), ("我", "不會啊 我也想多跟你聊一下"), ("對方", "你對每個人都這樣嗎"),
                ("我", "只有你"), ("對方", "...討厭 我臉好燙")],
     [ev(BIG, ["曖昧戀愛"], "我", "進行中", [1, 2, 3, 4, 5])]),
    ("和好", [("我", "那天我講話太重了 對不起"), ("對方", "我也有錯啦"), ("我", "一個月沒講話超怪的"), ("對方", "和好啦 明天一起吃飯")],
     [ev(BIG, ["友誼"], "我", "已發生", [1, 2, 3, 4])]),
    ("當上社長", [("對方", "投票結果出來了 你當選社長"), ("我", "真的假的 我以為會是學姊"), ("對方", "攝影社靠你了")],
     [ev(BIG, ["社團"], "我", "已發生", [1, 3])]),
    ("比賽", [("對方", "系籃今天冠軍!!!"), ("我", "延長賽贏三分 我腿都軟了"), ("對方", "你最後那兩顆罰球有夠猛")],
     [ev(BIG, ["社團"], "我", "已發生", [1, 2, 3])]),
    ("兩件事", [("我", "工數被當了..."), ("對方", "拍拍 明年再修"), ("我", "你勒 研究所放榜了嗎"), ("對方", "上了! 正取")],
     [ev(BIG, ["課業"], "我", "已發生", [1]), ev(BIG, ["課業"], "對方", "已發生", [4])]),
    ("藏在閒聊裡", [("對方", "在幹嘛"), ("我", "看棒球 你勒"), ("對方", "整理東西"), ("我", "大掃除喔"),
                ("對方", "沒 我下禮拜要休學回家了"), ("我", "什麼!?"), ("對方", "家裡有事 之後再跟你說"),
                ("我", "好 有需要跟我講"), ("對方", "嗯 比賽幾比幾"), ("我", "三比二")],
     [ev(BIG, ["課業", "其他"], "對方", "打算", [5, 7])]),
    ("趕作業", [("我", "你資結作業寫完沒"), ("對方", "剩第三題 遞迴一直錯"), ("我", "我也是 今天要熬夜了")],
     [ev(SMALL, ["課業"], "我", "進行中", [1, 2, 3])]),
    ("社團練習", [("對方", "明天晚上七點練合唱 不要遲到"), ("我", "好 我會帶譜"), ("對方", "女高音那段要重練")],
     [ev(SMALL, ["社團"], "我", "打算", [1, 2, 3])]),
    ("請人幫忙", [("我", "禮拜六可以幫我顧社團的攤位嗎"), ("對方", "幾點"), ("我", "兩點到四點"), ("對方", "可以啊")],
     [ev(SMALL, ["社團"], "我", "打算", [1, 3, 4])]),
    ("多人對話", [("阿布", "明天誰要載我去河堤練球"), ("我", "我沒機車"), ("小威", "我載你 六點樓下等"), ("阿布", "讚")],
     [ev(SMALL, ["社團", "友誼", "其他"], "對方", "打算", [1, 3])]),
    ("多人裡的大事", [("阿布", "跟大家說 我申請到交換學生了"), ("小威", "哇 去哪"), ("阿布", "日本 二月走"), ("我", "恭喜 幫你辦歡送會")],
     [ev(BIG, ["課業", "其他"], "對方", "已發生", [1, 3])]),
]


def match(gold, predicted):
    """狀態有交集、依據也有重疊才算找到，而且一個答案只配一個事件。"""
    pairs, free = [], list(predicted)
    for g in gold:
        fits = [p for p in free if set(g["states"]) & set(p["states"]) and set(g["evidence"]) & set(p["evidence"])]
        if fits:
            best = max(fits, key=lambda p: sum(g[k] == p[k] for k in ("importance", "subject", "progress")))
            free.remove(best)
            pairs.append((g, best))
    return pairs


def to_segment(turns):
    messages = [analyze.Message(i, "2010-10-10 20:00:00", who, "me" if who == "我" else "them", text)
                for i, (who, text) in enumerate(turns, 1)]
    return analyze.Segment(0, "", 0, any(who not in ("我", "對方") for who, _ in turns),
                           "2010-10-10 20:00:00", messages)


def frac(a, b):
    return "%d/%d" % (a, b)


def run(model):
    print("\n== %s" % model, flush=True)
    rows, begin = [], time.time()
    for name, turns, gold in CASES:
        content = analyze.ask(model, analyze.build_prompt(to_segment(turns), None), 1)
        result = analyze.check(content, len(turns))
        events, dropped = result or ([], 0)
        pairs = match(gold, events)
        rows.append({"case": name, "valid": result is not None, "dropped": dropped, "gold": gold,
                     "events": events, "pairs": pairs, "raw": content})
        print("  %s：答案 %d，找到 %d，模型列出 %d%s" % (
            name, len(gold), len(pairs), len(events), "" if result else "（格式錯誤）"), flush=True)
    seconds = (time.time() - begin) / len(CASES)
    analyze.call("/api/generate", {"model": model, "keep_alive": 0, "stream": False})

    gold = [g for r in rows for g in r["gold"]]
    pairs = [p for r in rows for p in r["pairs"]]
    print("  --")
    print("  格式正確：%s" % frac(sum(r["valid"] for r in rows), len(rows)))
    for level in (BIG, SMALL):
        print("  找到%s的事：%s" % (level, frac(sum(g["importance"] == level for g, _ in pairs),
                                          sum(g["importance"] == level for g in gold))))
    print("  閒聊沒有誤判：%s" % frac(sum(r["valid"] and not r["events"] for r in rows if not r["gold"]),
                               sum(not r["gold"] for r in rows)))
    print("  多列的事件：%d" % (sum(len(r["events"]) for r in rows) - len(pairs)))
    for label, key in (("重要程度", "importance"), ("主角", "subject"), ("進度", "progress")):
        print("  %s正確：%s" % (label, frac(sum(g[key] == p[key] for g, p in pairs), len(pairs))))
    print("  平均每段：%.1f 秒" % seconds)
    return {"model": model, "prompt_version": analyze.PROMPT_VERSION, "seconds": seconds, "cases": rows}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="msn-memories eval", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", required=True)
    ap.add_argument("--out", default="msn_eval_result.json")
    args = ap.parse_args(argv)
    results = []
    for model in args.models:
        try:
            results.append(run(model))
        except analyze.OllamaError as e:
            print("  %s 沒跑完：%s" % (model, e))
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)

