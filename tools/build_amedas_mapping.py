#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
各地点の最寄りアメダス観測地点の対応づけを作り、tools/points.json に
書き込む（一度だけ実行する保守用スクリプト）。

現在値の10分更新（tools/update_current.py）は、地点ごとに決まった
観測地点の値を使う。実行のたびに最寄りを探し直すと、欠測のたびに
観測地点が揺れて値の素性が追えなくなるため、対応はここで固定する。

対応の決め方:
- 候補は、気象庁の観測地点一覧（amedastable.json）で「気温を観測する」
  観測地点だけにする。観測要素を表す文字列 elems の先頭が '1' の地点が
  気温の観測地点（2026-11-28 の実データで、観測値ファイルに temp の
  項目を持つ地点と完全一致することを確認済み。全916地点）。
- 各地点から候補までハバーサイン距離を測り、最も近い地点を選ぶ。
- 湿度は、選んだ観測地点が湿度も観測する場合（elems の7文字目が '1'）
  だけ現在値の更新対象になる（全体生成の observation() と同じ扱い）。

書き込む項目（地点ごと）:
- amedas_station_code: 観測地点のコード
- amedas_station_name: 観測地点名（漢字）
- amedas_station_distance_km: 地点からの距離（km、小数1桁）
- amedas_station_humidity: その観測地点が湿度を観測するか

Python 標準ライブラリのみ。
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from generate import POINTS_DEF, fetch_json, haversine_km  # noqa: E402

AMEDAS_TABLE_URL = "https://www.jma.go.jp/bosai/amedas/const/amedastable.json"


def observes(elems, index):
    return elems is not None and len(elems) > index and elems[index] == "1"


def main():
    table = fetch_json(AMEDAS_TABLE_URL)
    candidates = []
    for code, entry in table.items():
        lat = entry.get("lat") or []
        lon = entry.get("lon") or []
        if len(lat) < 2 or len(lon) < 2:
            continue
        if not observes(entry.get("elems"), 0):
            continue  # 気温を観測しない地点（雨量のみ等）は候補にしない
        candidates.append({
            "code": code,
            "name": entry.get("kjName") or "",
            "latitude": lat[0] + lat[1] / 60.0,
            "longitude": lon[0] + lon[1] / 60.0,
            "humidity": observes(entry.get("elems"), 6),
        })
    print(f"temperature stations: {len(candidates)}")

    with open(POINTS_DEF, encoding="utf-8") as f:
        points = json.load(f)

    distances = []
    used = {}
    for point in points:
        best = None
        best_dist = None
        for st in candidates:
            dist = haversine_km(point["latitude"], point["longitude"],
                                st["latitude"], st["longitude"])
            if best_dist is None or dist < best_dist:
                best = st
                best_dist = dist
        point["amedas_station_code"] = best["code"]
        point["amedas_station_name"] = best["name"]
        point["amedas_station_distance_km"] = round(best_dist, 1)
        point["amedas_station_humidity"] = best["humidity"]
        distances.append((best_dist, point["id"], point["name"],
                          best["code"], best["name"]))
        used[best["code"]] = used.get(best["code"], 0) + 1

    with open(POINTS_DEF, "w", encoding="utf-8") as f:
        json.dump(points, f, ensure_ascii=False, indent=1)
        f.write("\n")

    distances.sort()
    values = [d[0] for d in distances]
    n = len(values)
    median = values[n // 2] if n % 2 else (values[n // 2 - 1] + values[n // 2]) / 2
    print(f"points: {n}, distinct stations used: {len(used)}")
    print(f"distance km: min={values[0]:.1f} median={median:.1f} "
          f"mean={sum(values) / n:.1f} max={values[-1]:.1f}")
    print("farthest 10:")
    for dist, pid, pname, code, sname in distances[-10:]:
        print(f"  {pid} ({pname}) -> {code} ({sname}): {dist:.1f} km")
    over = [d for d in distances if d[0] > 30]
    print(f"points farther than 30 km: {len(over)}")
    hum = sum(1 for p in points if p["amedas_station_humidity"])
    print(f"points whose station observes humidity: {hum}/{n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
