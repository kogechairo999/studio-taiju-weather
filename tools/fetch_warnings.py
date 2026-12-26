#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
気象庁防災情報XML（PULL型）から、警報・注意報を取得するモジュール。

取得源（2026-12-26に公式の実物で確認済み）:
- 情報提供ページ: https://xml.kishou.go.jp/xmlpull.html
  PULL型はユーザー登録不要。高頻度フィード（毎分更新・直近10分）と
  長期フィード（毎時更新・数日分）がある。
- 利用にあたっての留意事項: https://xml.kishou.go.jp/considerationforxml.pdf
  二次利用は気象業務法の趣旨に反しない限り原則として制限なし。
  ただし元の電文の本質を損なう編集は認められず、編集して流通させる場合は
  編集されていることと編集責任を明示すること。
- 1日10GB以上のダウンロードでアクセス遮断（公式ページ明記）。
  本モジュールは長期フィード（約3.5MB）を1時間に1回と、
  府県予報区ごとの最新電文だけを取得するため、遠く及ばない。

方式:
- 随時・長期フィード (extra_l.xml) から、タイトルが
  「気象特別警報・警報・注意報」（電文コード VPWW53）のエントリを拾い、
  府県予報区ごとに updated が最新の電文だけを取得する。
  VPWW53 は発表のたびに、その府県予報区の全区域の現況を全量で含むため、
  最新の1件で現在の発表状況が確定する。
- 電文 Body の Warning（type="気象警報・注意報（一次細分区域等）"）を読み、
  一次細分区域コード → 発表中の警報・注意報（Status が 発表/継続 のもの）
  の対応を作る。名前・状態・付加事項は電文の原文のまま使い、
  値の編集・作り替えはしない（区域単位の切り出しだけを行う）。
- InfoType が「取消」の電文は、その府県予報区の発表を全て取り消すもの
  として扱う（発表なし）。

generate.py から import して使う。単体実行すると、取得結果の要約を
標準出力に出す（検証用）。
"""

import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime

FEED_URL = "https://www.data.jma.go.jp/developer/xml/feed/extra_l.xml"
UA = "studio-taiju-weather/1.0 (+https://github.com/kogechairo999/studio-taiju-weather)"
TIMEOUT = 30
FEED_TITLE = "気象特別警報・警報・注意報"
WARNING_TYPE_AREA = "気象警報・注意報（一次細分区域等）"

ATOM = "{http://www.w3.org/2005/Atom}"


def _local(tag):
    return tag.split("}", 1)[1] if "}" in tag else tag


def _children(el, name):
    return [c for c in el if _local(c.tag) == name]


def _child(el, name):
    for c in el:
        if _local(c.tag) == name:
            return c
    return None


def _text(el, name):
    c = _child(el, name) if el is not None else None
    return (c.text or "").strip() if c is not None and c.text else ""


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
        return res.read()


def latest_warning_urls(feed_bytes):
    """フィード → {府県予報区コード: (updated, 電文URL)}（VPWW53の最新のみ）。"""
    root = ET.fromstring(feed_bytes)
    latest = {}
    for entry in _children(root, "entry"):
        if _text(entry, "title") != FEED_TITLE:
            continue
        link = _child(entry, "link")
        href = link.get("href") if link is not None else ""
        # ファイル名の形: <日時>_<連番>_VPWW53_<office>.xml
        parts = href.rsplit("/", 1)[-1].split("_")
        if len(parts) < 4 or parts[2] != "VPWW53":
            continue
        office = parts[3].split(".")[0]
        updated = _text(entry, "updated")
        if office not in latest or updated > latest[office][0]:
            latest[office] = (updated, href)
    return latest


def parse_warning_report(xml_bytes):
    """VPWW53 電文 → {一次細分区域コード: 発表状況} 。

    返り値の各値は:
    {
      "issued_at": 発表時刻 (ReportDateTime, JST表記),
      "office": 発表官署名,
      "headline": 見出し文 (Headline/Text),
      "area_name": 一次細分区域名,
      "items": [{"name", "code", "status", "notes": [...]}],
    }
    発表中の項目が無い区域は含めない。InfoType=取消 の電文は空 dict。
    """
    root = ET.fromstring(xml_bytes)
    head = _child(root, "Head")
    if head is None:
        return {}
    if _text(head, "InfoType") == "取消":
        return {}
    issued_at = _text(head, "ReportDateTime")
    control = _child(root, "Control")
    office = _text(control, "PublishingOffice")
    headline_el = _child(head, "Headline")
    headline = _text(headline_el, "Text")

    body = _child(root, "Body")
    if body is None:
        return {}
    result = {}
    for warning in _children(body, "Warning"):
        if warning.get("type") != WARNING_TYPE_AREA:
            continue
        for item in _children(warning, "Item"):
            area = _child(item, "Area")
            if area is None:
                continue
            area_code = _text(area, "Code")
            area_name = _text(area, "Name")
            kinds = []
            for kind in _children(item, "Kind"):
                status = _text(kind, "Status")
                if status not in ("発表", "継続"):
                    continue
                notes = []
                addition = _child(kind, "Addition")
                if addition is not None:
                    for note in _children(addition, "Note"):
                        if note.text and note.text.strip():
                            notes.append(note.text.strip())
                kinds.append({
                    "name": _text(kind, "Name"),
                    "code": _text(kind, "Code") or None,
                    "status": status,
                    "notes": notes,
                })
            if area_code and kinds:
                result[area_code] = {
                    "issued_at": issued_at,
                    "office": office,
                    "headline": headline,
                    "area_name": area_name,
                    "items": kinds,
                }
    return result


def fetch_warnings():
    """全府県予報区の最新電文を読み、一次細分区域ごとの発表状況を返す。

    失敗した府県予報区は結果に含めない（呼び出し側で前回値を引き継ぐ）。
    戻り値: (area_map, failed_offices)
    """
    feed = fetch(FEED_URL)
    latest = latest_warning_urls(feed)
    area_map = {}
    failed = []
    for office, (_updated, url) in sorted(latest.items()):
        try:
            parsed = parse_warning_report(fetch(url))
        except Exception as e:
            print(f"[warn] warnings: office {office} failed: {e}",
                  file=sys.stderr)
            failed.append(office)
            continue
        area_map.update(parsed)
    return area_map, failed


def main():
    area_map, failed = fetch_warnings()
    print(f"areas with active warnings: {len(area_map)} "
          f"(failed offices: {failed})")
    for code in sorted(area_map):
        info = area_map[code]
        names = "、".join(k["name"] for k in info["items"])
        print(f"{code} {info['area_name']}: {names} "
              f"({info['issued_at']} {info['office']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
