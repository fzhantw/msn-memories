"""盤點 MSN 對話資料夾，只印統計數字。

不會印出訊息內容、暱稱、帳號或檔名，也不會寫入任何檔案或連網。

    msn-memories inventory <資料夾>
"""
import argparse
import collections
import datetime
import os
import re
import sys
import xml.etree.ElementTree as ET

KNOWN = {"Message", "Leave", "Join", "Invitation", "InvitationResponse"}
MERGE_GAP = datetime.timedelta(hours=12)


def mask(text):
    """2010/9/21 上午 12:47:25 → 9999/9/99 中中 99:99:99"""
    return re.sub(r"[^\x00-\x7f]", "中", re.sub(r"[A-Za-z]", "a", re.sub(r"\d", "9", text)))[:40]


def parse_utc(text):
    for pattern in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return datetime.datetime.strptime(text or "", pattern)
        except ValueError:
            pass
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="msn-memories inventory", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", help="放 XML 的資料夾，會往下找所有子資料夾")
    ap.add_argument("--utc-offset", type=float, default=8, help="當地時間比 UTC 快幾小時（預設 8，台灣）")
    args = ap.parse_args(argv)
    if not os.path.isdir(args.folder):
        sys.exit("找不到資料夾")
    offset = datetime.timedelta(hours=args.utc_offset)

    paths = sorted(os.path.join(d, f) for d, _, names in os.walk(args.folder)
                   for f in names if f.lower().endswith(".xml"))
    tags, years, months, formats, sizes = (collections.Counter() for _ in range(5))
    name_files = collections.defaultdict(set)
    seen, failed = set(), 0
    duplicates = no_time = sessions = segments = long_segments = group_files = chars = other_tags = 0

    for index, path in enumerate(paths):
        try:
            root = ET.parse(path).getroot()
        except (ET.ParseError, OSError, ValueError, LookupError):
            failed += 1
            continue
        session_ids, last, count, messages, is_group = set(), None, 0, 0, False
        for entry in root:
            if entry.tag in KNOWN:
                tags[entry.tag] += 1
            else:
                other_tags += 1
            session_ids.add(entry.get("SessionID"))
            formats[(mask(entry.get("Date", "無")), mask(entry.get("Time", "無")))] += 1
            for user in entry.iter("User"):
                name_files[user.get("FriendlyName")].add(index)
            if entry.tag != "Message":
                continue
            messages += 1
            is_group = is_group or len(entry.findall("To/User")) > 1
            text = "".join(entry.find("Text").itertext()) if entry.find("Text") is not None else ""
            sender = entry.find("From/User")
            key = (entry.get("DateTime"), sender.get("FriendlyName") if sender is not None else None, text)
            if entry.get("DateTime") and key in seen:
                duplicates += 1
                continue
            seen.add(key)
            chars += len(text)
            utc = parse_utc(entry.get("DateTime"))
            if utc is None:
                no_time += 1
                continue
            local = utc + offset
            years[local.year] += 1
            months[(local.year, local.month)] += 1
            if last is None or abs(utc - last) > MERGE_GAP:
                segments += 1
                long_segments += count >= 5
                count = 0
            count += 1
            last = utc
        long_segments += count >= 5
        sessions += len(session_ids)
        group_files += is_group
        sizes["0" if messages == 0 else "1–9" if messages < 10 else "10–99" if messages < 100
              else "100–999" if messages < 1000 else "1000 以上"] += 1

    parsed = len(paths) - failed
    print("XML 檔　　　　　%d（讀取失敗 %d）" % (len(paths), failed))
    print("訊息　　　　　　%d（扣掉重複後 %d）" % (tags["Message"], tags["Message"] - duplicates))
    print("總字數　　　　　%d" % chars)
    print("原始 session　　%d" % sessions)
    print("合併後的段落　　%d（其中 5 則以上 %d）" % (segments, long_segments))
    print("含多人對話的檔　%d" % group_files)
    print("沒有標準時間　　%d" % no_time)
    print("暱稱總數　　　　%d" % len(name_files))
    print("出現在一成以上檔案的暱稱數　%d" % sum(len(v) > max(1, parsed * 0.1) for v in name_files.values()))
    print("紀錄種類　　　　%s" % "、".join("%s %d" % kv for kv in tags.most_common()))
    print("未知種類　　　　%d" % other_tags)
    if months:
        print("期間　　　　　　%d-%02d 到 %d-%02d" % (min(months) + max(months)))
    print("\n每年訊息數")
    for year in sorted(years):
        print("  %d　%d" % (year, years[year]))
    print("\n每個檔案的訊息數")
    for label in ("0", "1–9", "10–99", "100–999", "1000 以上"):
        print("  %s 則　%d 個檔" % (label, sizes[label]))
    print("\n日期與時間格式（數字換成 9、中文換成「中」、英文換成 a）")
    for (date, clock), n in formats.most_common(12):
        print("  %s　%s　%d" % (date, clock, n))

