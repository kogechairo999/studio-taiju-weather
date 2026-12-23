#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Studio Taiju「天気の置き場」現在値の10分更新スクリプト。

全体生成（tools/generate.py、1時間ごと）とは別に、地点ファイル
(data/points/<id>.json) の `current`（現在値）だけをアメダスの最新
観測で差し替える。予報（today / tomorrow / day_after_tomorrow /
hourly）と生成時刻（generated_at）は一切触らない。現在値の更新時刻は
current_updated_at に別項目として記録するので、「現在値は新しいが
予報は古い」ことがファイルからそのまま分かる。

取得はアメダスだけ（全体をまとめた観測ファイル1回＋観測地点一覧1回
＋最新時刻1回）。Open-Meteo など他の取得元の枠は使わない。

差し替える項目（アメダスにあるものだけ。数字の作り替え・平均はしない）:
- temp_c: 気温
- wind_speed_kmh: 風速（m/s → km/h の単位換算のみ、全体生成と同じ）
- wind_direction_deg: 風向（16方位コード → 度、全体生成と同じ変換）
- humidity_pct: 湿度（観測している観測地点のみ）
天気コード・体感気温などアメダスに無い項目は全体生成の値を残す。
current には降水量の項目自体が無いため、降水量は追加しない
（ファイル形式を変えないため）。

観測地点は tools/points.json の対応づけ（amedas_station_code、
tools/build_amedas_mapping.py で作成）を正とする。対応づけの観測地点が
欠測している場合だけ、全体生成と同じ「気温のある最寄り地点（60km
以内）」の探し方でその回の観測地点を決める。

保険（全体生成と同じ考え方）:
- アメダスの取得自体が失敗したら、その回はどのファイルも書き換えず、
  終了コード 1 で終わる（前回のファイルがそのまま残る）。
- 地点ファイルが無い・読めない地点、観測値が取れない地点は、
  その地点のファイルを書き換えずに残す。
- 実行結果は data/current_status.json に記録する（見張りが
  現在値の鮮度を確かめるためのファイル）。

Python 標準ライブラリのみ。共通の定数・関数は generate.py から借りる。
"""

import json
import os
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from generate import (  # noqa: E402
    ATTRIBUTIONS, DATA_DIR, JST, POINTS_DEF, POINTS_DIR,
    fetch_json, fetch_text, haversine_km, r1,
)

AMEDAS_TABLE_URL = "https://www.jma.go.jp/bosai/amedas/const/amedastable.json"
AMEDAS_LATEST_URL = "https://www.jma.go.jp/bosai/amedas/data/latest_time.txt"
AMEDAS_MAP_URL = "https://www.jma.go.jp/bosai/amedas/data/map/{}.json"
CANONICAL_SOURCES = ["jma", "open-meteo", "openweather", "met-norway", "7timer"]
FALLBACK_MAX_KM = 60.0
# 気象庁は最新時刻ファイルの切り替えが観測マップの公開より早いことが
# あり、その境目では観測マップが 404 になる（2026-12-23 に実発生し、
# その回の更新が丸ごと落ちた）。少し待って最新時刻から取り直せば
# 大抵はそろうので、取得は数回まで粘る。全て失敗したときの扱いは
# 従来どおり（その回は書き換えず、終了コード 1 で終わる）。
FETCH_ATTEMPTS = 4
FETCH_WAIT_SEC = 30


def fetch_amedas():
    """最新時刻と観測マップを取得する。失敗したら例外を上げる。"""
    last_error = None
    for attempt in range(FETCH_ATTEMPTS):
        try:
            latest = fetch_text(AMEDAS_LATEST_URL)
            moment = datetime.fromisoformat(latest)
            amedas_map = fetch_json(
                AMEDAS_MAP_URL.format(moment.strftime("%Y%m%d%H%M%S")))
            return moment, amedas_map
        except Exception as e:
            last_error = e
            if attempt + 1 < FETCH_ATTEMPTS:
                print(f"[warn] amedas fetch attempt {attempt + 1} failed:"
                      f" {e}; retrying", file=sys.stderr)
                time.sleep(FETCH_WAIT_SEC)
    raise last_error


def extract_values(entry):
    """アメダス観測エントリ → current に差し替える項目（値があるものだけ）。"""
    def val(key):
        item = entry.get(key)
        return item[0] if item and item[0] is not None else None

    values = {}
    temp = val("temp")
    if temp is not None:
        values["temp_c"] = temp
    humidity = val("humidity")
    if humidity is not None:
        values["humidity_pct"] = int(humidity)
    wind_ms = val("wind")
    if wind_ms is not None:
        values["wind_speed_kmh"] = r1(wind_ms * 3.6)
    wind_dir_code = val("windDirection")
    if wind_dir_code is not None and 1 <= int(wind_dir_code) <= 16:
        values["wind_direction_deg"] = (int(wind_dir_code) * 22.5) % 360.0
    return values


def load_station_coords():
    """代替探し用に観測地点の座標を読む。失敗したら None（代替なしで続行）。"""
    try:
        table = fetch_json(AMEDAS_TABLE_URL)
    except Exception as e:
        print(f"[warn] amedas table load failed (fallback unavailable): {e}",
              file=sys.stderr)
        return None
    stations = []
    for code, entry in table.items():
        lat = entry.get("lat") or []
        lon = entry.get("lon") or []
        if len(lat) < 2 or len(lon) < 2:
            continue
        stations.append({
            "code": code,
            "latitude": lat[0] + lat[1] / 60.0,
            "longitude": lon[0] + lon[1] / 60.0,
        })
    return stations


def fallback_station(point, amedas_map, stations):
    """全体生成の observation() と同じ探し方: 気温のある最寄り地点。"""
    if not stations:
        return None, None
    best = None
    best_dist = FALLBACK_MAX_KM
    for st in stations:
        entry = amedas_map.get(st["code"])
        if not entry or not entry.get("temp") or entry["temp"][0] is None:
            continue
        dist = haversine_km(point["latitude"], point["longitude"],
                            st["latitude"], st["longitude"])
        if dist < best_dist:
            best = (st["code"], entry)
            best_dist = dist
    return best if best else (None, None)


def apply_current(doc, values, station_code, observed_at, now):
    """doc の current を観測値で差し替える（予報と generated_at は触らない）。"""
    current = doc.setdefault("current", {})
    sources = current.setdefault("field_sources", {})
    for field, value in values.items():
        current[field] = value
        sources[field] = "jma"
    current["observed_at"] = observed_at
    current["amedas_station_code"] = station_code

    used = set(doc.get("sources_used") or [])
    if any(s == "jma" for s in sources.values()):
        used.add("jma")
    doc["sources_used"] = [s for s in CANONICAL_SOURCES if s in used]
    doc["attributions"] = [ATTRIBUTIONS[s] for s in doc["sources_used"]]

    # current_updated_at は generated_at の直後に置く（並びをそろえる）。
    ordered = {}
    for key in ("format_version", "generated_at", "generated_at_epoch_ms"):
        if key in doc:
            ordered[key] = doc[key]
    ordered["current_updated_at"] = now.isoformat()
    ordered["current_updated_at_epoch_ms"] = int(now.timestamp() * 1000)
    for key, value in doc.items():
        if key not in ordered:
            ordered[key] = value
    doc.clear()
    doc.update(ordered)


def main():
    now = datetime.now(JST).replace(microsecond=0)

    # アメダスの取得が失敗したら、その回は一切書き換えずに失敗で終わる。
    # 取得自体は fetch_amedas が数回まで粘る（境目の 404 対策）。
    try:
        moment, amedas_map = fetch_amedas()
    except Exception as e:
        print(f"[error] amedas fetch failed: {e}", file=sys.stderr)
        return 1
    observed_at = moment.isoformat()
    stations = load_station_coords()

    with open(POINTS_DEF, encoding="utf-8") as f:
        points = json.load(f)

    results = {}
    for point in points:
        pid = point["id"]
        path = os.path.join(POINTS_DIR, pid + ".json")
        if not os.path.exists(path):
            results[pid] = "missing_file"
            continue
        try:
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
        except Exception as e:
            print(f"[warn] {pid}: point file unreadable -> kept_previous ({e})",
                  file=sys.stderr)
            results[pid] = "kept_previous"
            continue

        station_code = point.get("amedas_station_code")
        entry = amedas_map.get(station_code) if station_code else None
        values = extract_values(entry) if entry else {}
        if "temp_c" not in values:
            # 対応づけの観測地点が欠測。その回だけ代替の観測地点を探す。
            fb_code, fb_entry = fallback_station(point, amedas_map, stations)
            if fb_entry is not None:
                fb_values = extract_values(fb_entry)
                if "temp_c" in fb_values:
                    station_code, values = fb_code, fb_values
        if "temp_c" not in values:
            print(f"[warn] {pid}: no amedas observation -> kept_previous",
                  file=sys.stderr)
            results[pid] = "kept_previous"
            continue

        apply_current(doc, values, station_code, observed_at, now)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
            f.write("\n")
        results[pid] = "updated"

    updated = sum(1 for v in results.values() if v == "updated")
    kept = sum(1 for v in results.values() if v == "kept_previous")
    missing = sum(1 for v in results.values() if v == "missing_file")
    status = {
        "format_version": 1,
        "updated_at": now.isoformat(),
        "updated_at_epoch_ms": int(now.timestamp() * 1000),
        "amedas_observed_at": observed_at,
        "run_result": "ok" if updated > 0 else "failed",
        "points_total": len(points),
        "points_updated": updated,
        "points_kept_previous": kept,
        "points_missing_file": missing,
        "points_detail": results,
    }
    with open(os.path.join(DATA_DIR, "current_status.json"), "w",
              encoding="utf-8") as f:
        json.dump(status, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"done: updated={updated} kept={kept} missing={missing} "
          f"amedas_observed_at={observed_at}")
    return 0 if updated > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
