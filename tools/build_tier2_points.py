#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
第2段（tier=2）の地点を追加し、tools/points.json を更新する保守用
スクリプト（一度だけ実行する。2026-12-27 の地点拡張 303→約840 の実施）。

選定の考え方（地点拡張_調査報告_20261227.md の推奨案の実施）:
- 候補は、気象庁の観測地点一覧（amedastable.json）で「気温を観測する」
  観測地点（elems の先頭が '1'）のうち、既存地点（tier=1）のいずれからも
  15km を超えて離れているもの。既存地点の近くにある観測地点を足しても
  最寄り地点までの距離はほとんど縮まらないため、空白地帯を埋める分
  だけを足す。
- 追加地点同士が 5km 未満しか離れていない組があれば、既存地点に
  より近い方を落とす（観測地点同士は通常 10km 以上離れているため、
  念のための重複除去）。
- 追加地点の座標は観測地点そのものの座標。最寄りアメダスは自分自身
  （距離 0.0km）になる。
- 予報のコード（jma_office_code / jma_area_code / jma_temps_area_code）は
  推測で書かない。最も近い既存地点（コード照合済み）の組を候補にし、
  その予報区の実際の予報ファイル（forecast/<予報区>.json）の中に
  一次細分区域コードが実在することを照合してから採用する。気温コードは
  その予報ファイルの気温系列に載っている観測地点のうち、地点の座標に
  最も近いものを選ぶ（2026-11-28 の拡張と同じ決め方）。照合に失敗した
  候補は次の既存地点の組で試し、最後まで合わなければ追加しない。
- 地点名は観測地点の正式名（amedastable.json の kjName）を使う。

既存地点の変更は、西東京（id=nishitokyo）だけ:
- 座標を本人の住所（東京都西東京市南町4-11-16）ぴったりの座標へ変更
  （本人の決定。地点IDと最寄りアメダスの対応づけは維持する）。
- 名前を正式な市名「西東京市」へ変更（本人の訂正 2026-12-27）。

全地点に tier（1=毎時生成、2=3時間ごとの生成）を書き込む。

Python 標準ライブラリのみ。
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from generate import BASE, POINTS_DEF, fetch_json, haversine_km  # noqa: E402

AMEDAS_TABLE_URL = "https://www.jma.go.jp/bosai/amedas/const/amedastable.json"
FORECAST_URL = "https://www.jma.go.jp/bosai/forecast/data/forecast/{}.json"
MIN_DISTANCE_KM = 15.0       # 既存地点からこれより離れた観測地点だけ足す
PAIR_MIN_DISTANCE_KM = 5.0   # 追加地点同士の最小間隔
MAX_DONOR_TRIES = 8

NISHITOKYO_NEW = {
    "latitude": 35.723983,    # 東京都西東京市南町4-11-16（ジオコーダで
    "longitude": 139.541251,  # FULL_ADDRESS 一致した座標。本人の決定）
    "name": "西東京市",
}

_forecast_cache = {}


def load_forecast(office_code):
    if office_code not in _forecast_cache:
        try:
            _forecast_cache[office_code] = fetch_json(
                FORECAST_URL.format(office_code))
        except Exception as e:
            print(f"[warn] forecast load failed {office_code}: {e}",
                  file=sys.stderr)
            _forecast_cache[office_code] = None
    return _forecast_cache[office_code]


def forecast_codes(office_code):
    """予報ファイルから (天気系列の区域コード集合, 気温系列の地点コード
    リスト) を返す。取得できなければ None。"""
    raw = load_forecast(office_code)
    if not raw:
        return None
    weather_codes = set()
    temps_codes = []
    for report in raw:
        for ts in report.get("timeSeries") or []:
            areas = ts.get("areas") or []
            if not areas:
                continue
            first = areas[0]
            if "weathers" in first or "pops" in first:
                for a in areas:
                    code = (a.get("area") or {}).get("code")
                    if code:
                        weather_codes.add(code)
            if "temps" in first or "tempsMax" in first or "tempsMin" in first:
                for a in areas:
                    code = (a.get("area") or {}).get("code")
                    if code and code not in temps_codes:
                        temps_codes.append(code)
    return weather_codes, temps_codes


def slugify(en_name, code):
    slug = re.sub(r"[^a-z0-9]+", "-", (en_name or "").lower()).strip("-")
    return slug or f"amedas-{code}"


def main():
    table = fetch_json(AMEDAS_TABLE_URL)
    stations = {}
    for code, entry in table.items():
        lat = entry.get("lat") or []
        lon = entry.get("lon") or []
        if len(lat) < 2 or len(lon) < 2:
            continue
        elems = entry.get("elems") or ""
        stations[code] = {
            "code": code,
            "name": entry.get("kjName") or "",
            "en": entry.get("enName") or "",
            "latitude": lat[0] + lat[1] / 60.0,
            "longitude": lon[0] + lon[1] / 60.0,
            "humidity": len(elems) > 6 and elems[6] == "1",
            "temp": len(elems) > 0 and elems[0] == "1",
        }
    temp_stations = [s for s in stations.values() if s["temp"]]
    print(f"temperature stations: {len(temp_stations)}")

    with open(POINTS_DEF, encoding="utf-8") as f:
        points = json.load(f)
    existing = list(points)
    print(f"existing points: {len(existing)}")

    # --- 西東京の変更（座標・名前。IDとアメダス対応は維持） ---
    for p in existing:
        if p["id"] == "nishitokyo":
            print(f"nishitokyo before: lat={p['latitude']} lon={p['longitude']}"
                  f" name={p['name']}")
            p["latitude"] = NISHITOKYO_NEW["latitude"]
            p["longitude"] = NISHITOKYO_NEW["longitude"]
            p["name"] = NISHITOKYO_NEW["name"]
            print(f"nishitokyo after:  lat={p['latitude']} lon={p['longitude']}"
                  f" name={p['name']}")

    # --- 候補の選定 ---
    candidates = []
    for st in temp_stations:
        d = min(haversine_km(st["latitude"], st["longitude"],
                             p["latitude"], p["longitude"]) for p in existing)
        if d > MIN_DISTANCE_KM:
            candidates.append((d, st))
    candidates.sort(key=lambda x: -x[0])
    print(f"candidates beyond {MIN_DISTANCE_KM} km: {len(candidates)}")

    selected = []
    for d, st in candidates:
        if all(haversine_km(st["latitude"], st["longitude"],
                            s["latitude"], s["longitude"])
               >= PAIR_MIN_DISTANCE_KM for _, s in selected):
            selected.append((d, st))
    dropped_pair = len(candidates) - len(selected)
    print(f"selected after pair dedupe: {len(selected)}"
          f" (dropped {dropped_pair} close pairs)")

    # --- コードの対応づけ（実物の予報ファイルで照合） ---
    used_ids = {p["id"] for p in existing}
    new_points = []
    failed = []
    for d_nearest, st in selected:
        donors = sorted(
            existing,
            key=lambda p: haversine_km(st["latitude"], st["longitude"],
                                       p["latitude"], p["longitude"]))
        chosen = None
        for donor in donors[:MAX_DONOR_TRIES]:
            codes = forecast_codes(donor["jma_office_code"])
            if codes is None:
                continue
            weather_codes, temps_codes = codes
            if donor["jma_area_code"] not in weather_codes:
                continue
            temps_pick = None
            temps_dist = None
            for tc in temps_codes:
                tst = stations.get(tc)
                if not tst:
                    continue
                dist = haversine_km(st["latitude"], st["longitude"],
                                    tst["latitude"], tst["longitude"])
                if temps_dist is None or dist < temps_dist:
                    temps_pick, temps_dist = tc, dist
            if temps_pick is None:
                continue
            chosen = (donor, temps_pick)
            break
        if chosen is None:
            failed.append((st["code"], st["name"]))
            continue
        donor, temps_pick = chosen
        pid = slugify(st["en"], st["code"])
        if pid in used_ids:
            pid = f"{pid}-{st['code']}"
        used_ids.add(pid)
        new_points.append({
            "id": pid,
            "jma_office_code": donor["jma_office_code"],
            "latitude": round(st["latitude"], 6),
            "longitude": round(st["longitude"], 6),
            "name": st["name"],
            "prefecture": donor["prefecture"],
            "jma_area_code": donor["jma_area_code"],
            "jma_temps_area_code": temps_pick,
            "amedas_station_code": st["code"],
            "amedas_station_name": st["name"],
            "amedas_station_distance_km": 0.0,
            "amedas_station_humidity": st["humidity"],
            "tier": 2,
        })
    print(f"new points built: {len(new_points)}, failed: {len(failed)}")
    for code, name in failed:
        print(f"  [failed] {code} {name}: no verified donor")

    for p in existing:
        p["tier"] = 1
    all_points = existing + new_points

    backup = POINTS_DEF + ".bak-303"
    if not os.path.exists(backup):
        with open(backup, "w", encoding="utf-8") as f:
            json.dump(points, f, ensure_ascii=False, indent=1)
            f.write("\n")
        print(f"backup written: {backup}")
    with open(POINTS_DEF, "w", encoding="utf-8") as f:
        json.dump(all_points, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"total points: {len(all_points)} "
          f"(tier1={len(existing)}, tier2={len(new_points)})")

    # 名前の重なりを記録（同名は都道府県と id で区別される）
    from collections import Counter
    names = Counter(p["name"] for p in all_points)
    dup = {n: c for n, c in names.items() if c > 1}
    print(f"duplicate names: {len(dup)} names, "
          f"{sum(dup.values())} points involved")
    for n, c in sorted(dup.items()):
        ids = [p["id"] for p in all_points if p["name"] == n]
        print(f"  name dup: {n} x{c}: {ids}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
