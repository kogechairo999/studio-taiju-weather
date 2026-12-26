#!/usr/bin/env python3
"""report_summary.py の検証（ダミーデータ。ネットワークは使わない）。

確かめること（実況で直す_検討.md 2節の発動条件）：
- 重み合計3.0以上・報告者2者以上・比率2/3以上（雨）／1/3以下（乾き）
  の全部を満たしたときだけサマリが立つ
- 割れている（比率が中間）地点は立たない
- 30分より古い報告は数えない／同じ報告者は最新の1件だけ
- 本人区分（重み10.0）の単独では立たない（2者以上の条件は本人にも適用）
- 信頼できる報告者を含むかどうかが伝わる／最も重いパターンが残る
- uid の無い報告は doc_id で別人として数える

使い方: python3 tools/test_report_summary.py
"""
import os, sys
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import report_summary as rs

JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 26, 19, 0, tzinfo=JST)
NOW_MS = int(NOW.timestamp() * 1000)

FAILED = []


def check(name, cond):
    print(("OK  " if cond else "NG  ") + name)
    if not cond:
        FAILED.append(name)


def rep(pid, uid, doc, rain, minutes_ago, cond=None):
    at = NOW - timedelta(minutes=minutes_ago)
    return {
        "point_id": pid, "uid": uid, "doc_id": doc,
        "raining": rain,
        "condition": "rain" if rain else "no_rain",
        "sky_condition": cond or ("RAIN" if rain else "CLOUDY"),
        "reported_at": at.strftime("%Y-%m-%dT%H:%M"),
    }


def trust(users):
    return {"users": users}


def w(weight, tier="unevaluated"):
    return {"weight": weight, "tier": tier}


# 1. 雨側で立つ：重み1.0×3件・2者（片方が2件でも報告者は最新の1件だけ）
pts = rs.summarize(
    [rep("a", "u1", "d1", True, 5), rep("a", "u2", "d2", True, 10),
     rep("a", "u2", "d3", True, 3), rep("a", "u3", "d4", True, 20)],
    trust({}), NOW_MS)
check("雨側で立つ（3者・重み3.0）", pts.get("a", {}).get("side") == "rain")
check("報告者数は別人で数える（3）", pts["a"]["reporter_count"] == 3)
check("最新報告の時刻が残る",
      pts["a"]["latest_report_at_epoch_ms"] ==
      rs.parse_jst_ms((NOW - timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M")))

# 2. 重み不足では立たない：2件だけ（重み2.0）
pts = rs.summarize(
    [rep("a", "u1", "d1", True, 5), rep("a", "u2", "d2", True, 10)],
    trust({}), NOW_MS)
check("重み2.0では立たない", "a" not in pts)

# 3. 1者だけでは立たない（重みが足りても）
pts = rs.summarize(
    [rep("a", "u1", "d1", True, 5), rep("a", "u1", "d2", True, 3)],
    trust({"u1": w(10.0, "owner")}), NOW_MS)
check("本人区分の単独では立たない", "a" not in pts)

# 4. 本人＋もう1人が同じ側なら立つ
pts = rs.summarize(
    [rep("a", "owner", "d1", True, 5), rep("a", "u2", "d2", True, 10)],
    trust({"owner": w(10.0, "owner")}), NOW_MS)
check("本人＋1者で立つ", pts.get("a", {}).get("side") == "rain")
check("信頼できる報告者を含む（owner）", pts["a"]["includes_trusted"] is True)

# 5. 乾き側で立つ：比率ちょうど1/3
pts = rs.summarize(
    [rep("a", "u1", "d1", True, 5), rep("a", "u2", "d2", False, 10),
     rep("a", "u3", "d3", False, 15)],
    trust({}), NOW_MS)
check("比率1/3で乾き側に立つ", pts.get("a", {}).get("side") == "dry")

# 6. 割れていると立たない（2対2）
pts = rs.summarize(
    [rep("a", "u1", "d1", True, 5), rep("a", "u2", "d2", True, 10),
     rep("a", "u3", "d3", False, 5), rep("a", "u4", "d4", False, 10)],
    trust({}), NOW_MS)
check("割れていると立たない", "a" not in pts)

# 7. 古い報告は数えない（31分前は窓の外）
pts = rs.summarize(
    [rep("a", "u1", "d1", True, 31), rep("a", "u2", "d2", True, 5),
     rep("a", "u3", "d3", True, 10)],
    trust({}), NOW_MS)
check("31分前の報告は数えない（残り2件で立たない）", "a" not in pts)

# 8. 同じ報告者の連投は最新の1件だけ（古い雨→新しい乾きなら乾きで数える）
pts = rs.summarize(
    [rep("a", "u1", "d1", True, 20), rep("a", "u1", "d2", False, 5),
     rep("a", "u2", "d3", False, 10), rep("a", "u3", "d4", False, 15)],
    trust({}), NOW_MS)
check("連投は最新の1件（乾き3件で立つ）", pts.get("a", {}).get("side") == "dry")

# 9. trusted の重み（3.0）＋standard 1件で立つ／low（0.25）は効きが弱い
pts = rs.summarize(
    [rep("a", "u1", "d1", True, 5), rep("a", "u2", "d2", True, 10)],
    trust({"u1": w(3.0, "trusted")}), NOW_MS)
check("trusted 3.0＋1.0で立つ", pts.get("a", {}).get("side") == "rain")
check("includes_trusted が立つ", pts["a"]["includes_trusted"] is True)
pts = rs.summarize(
    [rep("a", "u1", "d1", True, 5), rep("a", "u2", "d2", True, 10),
     rep("a", "u3", "d3", True, 15)],
    trust({"u1": w(0.25, "low"), "u2": w(0.25, "low"),
           "u3": w(0.25, "low")}), NOW_MS)
check("low ばかりでは重み不足で立たない", "a" not in pts)

# 10. パターンは重みで一番のもの（雪の報告が重ければ SNOW）
pts = rs.summarize(
    [rep("a", "u1", "d1", False, 5, "SNOW"),
     rep("a", "u2", "d2", False, 10, "SNOW"),
     rep("a", "u3", "d3", False, 15, "CLOUDY")],
    trust({"u1": w(3.0, "trusted")}), NOW_MS)
check("最重量パターンが SNOW", pts.get("a", {}).get("top_condition") == "SNOW")

# 10b. 細分化したパターン（v1.2.1）は粒度のまま top_condition に残る
pts = rs.summarize(
    [rep("a", "u1", "d1", True, 5, "RAIN_HEAVY"),
     rep("a", "u2", "d2", True, 10, "RAIN_HEAVY"),
     rep("a", "u3", "d3", True, 15, "RAIN")],
    trust({}), NOW_MS)
check("細分化パターンが top_condition に残る（RAIN_HEAVY）",
      pts.get("a", {}).get("top_condition") == "RAIN_HEAVY")
pts = rs.summarize(
    [rep("a", "u1", "d1", False, 5, "SNOW_LIGHT"),
     rep("a", "u2", "d2", False, 10, "SNOW_LIGHT"),
     rep("a", "u3", "d3", False, 15, "SNOW_FLUFFY")],
    trust({}), NOW_MS)
check("雪の細分化も残る（SNOW_LIGHT）",
      pts.get("a", {}).get("top_condition") == "SNOW_LIGHT")
check("細分化でも乾き側に立つ", pts.get("a", {}).get("side") == "dry")

# 11. uid の無い報告は doc_id で数える
pts = rs.summarize(
    [rep("a", "", "d1", True, 5), rep("a", "", "d2", True, 10),
     rep("a", "", "d3", True, 15)],
    trust({}), NOW_MS)
check("uid 無しは doc_id で3者として立つ", pts.get("a", {}).get("side") == "rain")

# 12. 文書の形：生成時刻と format_version が入る／uid は含まれない
doc = rs.build_document(
    [rep("a", "secret-uid", "d1", True, 5), rep("a", "u2", "d2", True, 10),
     rep("a", "u3", "d3", True, 15)],
    trust({}), NOW)
check("文書の形（format_version・生成時刻）",
      doc["format_version"] == 1 and doc["generated_at_epoch_ms"] == NOW_MS)
check("サマリに uid を含めない", "secret-uid" not in str(doc))

print()
if FAILED:
    print(f"失敗 {len(FAILED)} 件: {FAILED}")
    sys.exit(1)
print("全項目合格")
