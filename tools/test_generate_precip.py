#!/usr/bin/env python3
"""降水確率の補完（2026-12-28）のテスト。

実機で西東京市の降水確率が時間別・日別とも丸ごと欠けた件の対策：
1. 気象庁の週間予報（raw[1]）の降水確率を、短期分が無い日に使う。
2. 短期予報の降水確率を6時間区間として時間別の補完に使う。
3. 系列段（MET Norway 等）に確率が無い地点では、Open-Meteo の
   補完取得で時間別・日別の確率を埋める。
"""
import os
import sys
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import generate
from generate import (JST, build_point, parse_jma_forecast,
                      parse_jma_pops_blocks, fetch_open_meteo_precip)


def fake_raw():
    """気象庁予報JSONの形（短期＋週間）。短期の pops は翌日まで、
    週間の pops は先頭日が空文字、という実物の特徴を再現する。"""
    return [
        {
            "reportDatetime": "2026-12-27T17:00:00+09:00",
            "timeSeries": [
                {"timeDefines": ["2026-12-27T17:00:00+09:00",
                                 "2026-12-28T00:00:00+09:00",
                                 "2026-12-29T00:00:00+09:00"],
                 "areas": [{"area": {"code": "130010"},
                            "weatherCodes": ["100", "100", "100"]}]},
                {"timeDefines": ["2026-12-27T18:00:00+09:00",
                                 "2026-12-28T00:00:00+09:00",
                                 "2026-12-28T06:00:00+09:00",
                                 "2026-12-28T12:00:00+09:00",
                                 "2026-12-28T18:00:00+09:00"],
                 "areas": [{"area": {"code": "130010"},
                            "pops": ["10", "10", "20", "20", "30"]}]},
                {"timeDefines": ["2026-12-28T00:00:00+09:00",
                                 "2026-12-28T09:00:00+09:00"],
                 "areas": [{"area": {"code": "44132"},
                            "temps": ["1", "11"]}]},
            ],
        },
        {
            "reportDatetime": "2026-12-27T17:00:00+09:00",
            "timeSeries": [
                {"timeDefines": ["2026-12-28T00:00:00+09:00",
                                 "2026-12-29T00:00:00+09:00",
                                 "2026-12-30T00:00:00+09:00",
                                 "2026-12-31T00:00:00+09:00",
                                 "2027-01-01T00:00:00+09:00",
                                 "2027-01-02T00:00:00+09:00",
                                 "2027-01-03T00:00:00+09:00"],
                 "areas": [{"area": {"code": "130010"},
                            "weatherCodes": ["100"] * 7,
                            "pops": ["", "40", "50", "60", "70", "20", "20"],
                            "reliabilities": ["A"] * 7}]},
                {"timeDefines": ["2026-12-28T00:00:00+09:00"],
                 "areas": [{"area": {"code": "44132"}, "tempsMin": ["0"],
                            "tempsMax": ["11"]}]},
            ],
        },
    ]


class TestWeeklyPops(unittest.TestCase):
    def test_weekly_fills_beyond_short_term(self):
        days = parse_jma_forecast(fake_raw(), "130010", "44132")
        # 短期の pops が届く日は短期の値（最大値）が正
        self.assertEqual(days["2026-12-28"]["precip_prob_max_pct"], 30)
        # 短期が届かない日は週間の値で埋まる
        self.assertEqual(days["2026-12-29"]["precip_prob_max_pct"], 40)
        self.assertEqual(days["2026-12-31"]["precip_prob_max_pct"], 60)
        self.assertEqual(days["2027-01-03"]["precip_prob_max_pct"], 20)

    def test_weekly_weather_code_not_taken(self):
        # 週間分の天気コードは取り込まない（短期が無い日の
        # weather_code は None のまま。系列段の値を使う）
        days = parse_jma_forecast(fake_raw(), "130010", "44132")
        self.assertIsNone(days["2026-12-30"]["weather_code"])

    def test_no_weekly_report(self):
        days = parse_jma_forecast(fake_raw()[:1], "130010", "44132")
        self.assertIsNone(days["2026-12-29"]["precip_prob_max_pct"])


class TestPopsBlocks(unittest.TestCase):
    def test_blocks_are_6h_from_defines(self):
        blocks = parse_jma_pops_blocks(fake_raw(), "130010")
        self.assertEqual(len(blocks), 5)
        start, end, value = blocks[1]
        self.assertEqual(start, datetime(2026, 12, 28, 0, 0, tzinfo=JST))
        self.assertEqual(end - start, timedelta(hours=6))
        self.assertEqual(value, 10)
        self.assertEqual(blocks[4][2], 30)


class FakeJma:
    def __init__(self, raw):
        self._raw = raw

    def forecast(self, office, area=None, temps=None):
        return parse_jma_forecast(self._raw, area, temps)

    def observation(self, lat, lon):
        return None

    def pops_blocks(self, office, area=None):
        return parse_jma_pops_blocks(self._raw, area)


def met_series(now):
    """MET Norway 相当（降水確率が一切無い系列）。"""
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    hours = []
    for i in range(24 * 4):
        t = start + timedelta(hours=i)
        hours.append({
            "time": t, "temp_c": 5.0, "humidity_pct": 70.0,
            "wind_speed_kmh": 5.0, "wind_direction_deg": 90.0,
            "dew_point_c": None, "pressure_hpa": 1015.0,
            "precip_prob_pct": None, "precip_mm": 0.0,
            "weather_code": 0,
        })
    return {"source": "met-norway", "hour_step": 1,
            "current": {"temp_c": 5.0, "apparent_temp_c": None,
                        "weather_code": 0, "wind_speed_kmh": 5.0,
                        "wind_direction_deg": 90.0, "humidity_pct": 70,
                        "pressure_hpa": 1015.0, "dew_point_c": None},
            "hours": hours, "daily": None}


POINT = {"id": "nishitokyo", "name": "西東京市", "prefecture": "東京都",
         "latitude": 35.723983, "longitude": 139.541251,
         "jma_office_code": "130000", "jma_area_code": "130010",
         "jma_temps_area_code": "44132"}


class TestBuildPointFill(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 28, 0, 30, tzinfo=JST)
        self.jma = FakeJma(fake_raw())

    def test_daily_all_days_filled_without_complement(self):
        # 補完取得が無くても、短期＋週間で8日分そろう範囲は埋まる
        doc = build_point(POINT, self.jma, met_series(self.now), self.now)
        probs = {d["date"]: d["precip_prob_max_pct"] for d in doc["days"]}
        self.assertEqual(probs["2026-12-28"], 30)
        self.assertEqual(probs["2026-12-29"], 40)
        self.assertEqual(probs["2027-01-03"], 20)
        # 週間が届かない +7 日目は、補完が無いので欠けたまま（偽らない）
        self.assertIsNone(probs["2027-01-04"])

    def test_daily_last_day_filled_by_complement(self):
        fill = {"hourly": {}, "daily": {"2027-01-04": 15}}
        doc = build_point(POINT, self.jma, met_series(self.now), self.now,
                          precip_fill=fill)
        last = doc["days"][-1]
        self.assertEqual(last["date"], "2027-01-04")
        self.assertEqual(last["precip_prob_max_pct"], 15)
        self.assertEqual(
            last["field_sources"]["precip_prob_max_pct"], "open-meteo")
        self.assertIn("open-meteo", doc["sources_used"])

    def test_hourly_filled_by_blocks_then_complement(self):
        # 補完なし：短期の区間確率（6時間）が時間別に入る
        doc = build_point(POINT, self.jma, met_series(self.now), self.now)
        by_time = {h["time"]: h["precip_prob_pct"] for h in doc["hourly"]}
        self.assertEqual(by_time["2026-12-28T03:00:00+09:00"], 10)
        self.assertEqual(by_time["2026-12-28T15:00:00+09:00"], 20)
        # 区間が届かない先の時間は欠けたまま
        self.assertIsNone(by_time["2026-12-30T03:00:00+09:00"])
        # 補完あり：補完の値が区間より優先され、届く範囲も広がる
        ms = int(datetime(2026, 12, 30, 3, 0, tzinfo=JST).timestamp()
                 * 1000)
        fill = {"hourly": {ms: 44}, "daily": {}}
        doc2 = build_point(POINT, self.jma, met_series(self.now),
                           self.now, precip_fill=fill)
        by_time2 = {h["time"]: h["precip_prob_pct"] for h in doc2["hourly"]}
        self.assertEqual(by_time2["2026-12-30T03:00:00+09:00"], 44)


class TestFetchPrecip(unittest.TestCase):
    def test_parse(self):
        raw = {
            "hourly": {"time": ["2026-12-28T00:00", "2026-12-28T01:00"],
                       "precipitation_probability": [10, None]},
            "daily": {"time": ["2026-12-28", "2026-12-29"],
                      "precipitation_probability_max": [30, 40]},
        }
        orig = generate.fetch_json
        generate.fetch_json = lambda url: raw
        try:
            out = fetch_open_meteo_precip(POINT)
        finally:
            generate.fetch_json = orig
        self.assertEqual(len(out["hourly"]), 1)
        self.assertEqual(out["daily"]["2026-12-29"], 40)


if __name__ == "__main__":
    unittest.main(verbosity=2)
