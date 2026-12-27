#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Studio Taiju「天気の置き場」生成スクリプト。

GitHub Actions から実行され、全国の地点ぶんの天気ファイル
(data/points/<id>.json) と一覧 (data/points.json)、状態 (data/status.json)
を生成する。公開サイトではなく、アプリ（そら支度・洗濯の乾き色）が
読むための裏側の仕組み。

地点は2段に分かれている（2026-12-27 の地点拡張で導入）:
- tier=1（従来の303地点）: 1時間ごとに生成する（--tier 1）。
- tier=2（アメダス観測地点ベースの追加地点）: 3時間ごとに別の実行で
  生成する（--tier 2）。この実行は一覧 (data/points.json) と
  data/status.json には触らず、状態は data/status_tier2.json に書く
  （一覧と status.json は tier=1 の実行が毎時作り直す）。
- 引数なし（--tier all）: 全地点を生成し、一覧と status.json も書く
  （従来どおりの動き。手元の検証用）。

取得の保険の連なり（本人の確定順）:
  気象庁 → Open-Meteo → MET Norway → OpenWeather → 7Timer!
  （2026-12-26順序変更: MET Norway は1時間刻み、OpenWeather は
  3時間刻みのため、予備段では MET Norway を先に試す。同日11時の回で
  Open-Meteo が7地点失敗し OpenWeather に落ち、実機の時間別予報が
  3時間刻みに見えた件を受けた変更）
- 気象庁は日別の予報（天気・降水確率・最高/最低気温）と現在値
  （アメダス観測）を担う。足りない項目は次の段が補い、項目ごとに
  出どころ (field_sources) を明記する。数字の平均や作り替えはしない。
- OpenWeather の鍵は環境変数 OPENWEATHER_API_KEY（GitHub Secrets）から
  読むだけ。鍵が無い環境ではこの段を飛ばす。鍵を URL 以外の場所
  （ログ・ファイル）に出すことは決してしない。
- 全段が失敗した地点は、既存ファイルを上書きせず前回のまま残す。

Python 標準ライブラリのみで動く（追加インストール不要）。
"""

import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from fetch_warnings import fetch_warnings
except Exception:  # 警報モジュールが読めない環境では警報なしで続ける
    fetch_warnings = None

JST = timezone(timedelta(hours=9))
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE, "data")
POINTS_DIR = os.path.join(DATA_DIR, "points")
POINTS_DEF = os.path.join(BASE, "tools", "points.json")
UA = "studio-taiju-weather/1.0 (+https://github.com/kogechairo999/studio-taiju-weather)"
TIMEOUT = 30
# OpenWeather 無料枠は 60回/分。1地点で2回呼ぶため、呼び出し間隔を
# 1.1秒以上あけて上限（約54回/分）を超えないようにする。
# 2026-12-21未明、Open-Meteo失敗が重なった回に間隔なしで連続呼び出しし、
# 鍵が一時ブロックされた（OpenWeatherからの通知メール）。
OW_MIN_INTERVAL = 1.1
_ow_last_call = 0.0
_ow_blocked = False

ATTRIBUTIONS = {
    "jma": "気象データ：気象庁（jma.go.jp）",
    "open-meteo": "天気データ：Open-Meteo（open-meteo.com）",
    "openweather": "Weather data provided by OpenWeather",
    "met-norway": "気象データ：MET Norway（api.met.no、CC BY 4.0）",
    "7timer": "Powered by 7Timer!",
}

# ---------------------------------------------------------------- HTTP

def fetch(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
        return res.read()


def fetch_json(url, headers=None):
    return json.loads(fetch(url, headers).decode("utf-8"))


def fetch_text(url):
    return fetch(url).decode("utf-8").strip()


# ---------------------------------------------------------------- コード変換
# そら支度アプリ側の変換表とそろえてある（JmaWeather.kt / OpenWeather.kt /
# MetNorway.kt / SevenTimer.kt）。天気コードは全て WMO コードに統一する。

JMA_CODE_MAP = {
    100: 0, 101: 1, 102: 80, 103: 80, 104: 85, 105: 85, 106: 80, 107: 80,
    108: 95, 110: 1, 111: 2, 112: 80, 113: 80, 114: 61, 115: 85, 116: 85,
    117: 71, 118: 80, 119: 95, 120: 80, 121: 80, 122: 80, 123: 95, 124: 85,
    125: 95, 126: 61, 127: 61, 128: 61, 130: 1, 131: 0, 132: 2, 140: 95,
    141: 85,
    200: 3, 201: 2, 202: 80, 203: 80, 204: 85, 205: 85, 206: 80, 207: 80,
    208: 95, 209: 45, 210: 2, 211: 2, 212: 80, 213: 80, 214: 61, 215: 85,
    216: 85, 217: 71, 218: 80, 219: 95, 220: 80, 221: 80, 222: 80, 223: 61,
    224: 61, 225: 71, 226: 71, 228: 85, 229: 85, 230: 85, 231: 45, 240: 95,
    250: 85,
    300: 63, 301: 61, 302: 61, 303: 61, 304: 61, 306: 65, 308: 65, 309: 61,
    311: 61, 313: 61, 314: 61, 315: 61, 316: 71, 317: 61, 322: 61, 323: 61,
    324: 61, 325: 61, 326: 71, 327: 71, 328: 65, 329: 61, 340: 71, 350: 95,
    400: 73, 401: 71, 402: 71, 403: 61, 405: 75, 406: 75, 407: 75, 409: 71,
    411: 71, 413: 71, 414: 61, 420: 71, 421: 71, 422: 71, 423: 71, 424: 71,
    425: 61, 426: 61, 427: 75, 428: 71, 429: 71, 430: 71, 450: 73,
}


def jma_to_wmo(code):
    try:
        number = int(str(code).strip())
    except (TypeError, ValueError):
        return 3
    if number in JMA_CODE_MAP:
        return JMA_CODE_MAP[number]
    return {1: 1, 2: 3, 3: 63, 4: 73}.get(number // 100, 3)


def openweather_to_wmo(wid):
    if 200 <= wid <= 232:
        return 95
    if 300 <= wid <= 321:
        return 51
    return {
        500: 61, 501: 63, 502: 65, 503: 65, 504: 65, 511: 66,
        520: 80, 521: 81, 522: 82, 531: 82,
        600: 71, 601: 73, 602: 75, 611: 71, 615: 71, 616: 71,
        612: 85, 613: 85, 620: 85, 621: 86, 622: 86,
        701: 45, 711: 45, 721: 45, 731: 45, 741: 48, 751: 45,
        761: 45, 762: 45, 771: 3, 781: 95,
        800: 0, 801: 1, 802: 2, 803: 3, 804: 3,
    }.get(wid, 3)


MET_SYMBOL_MAP = {
    "clearsky": 0, "fair": 1, "partlycloudy": 2, "cloudy": 3, "fog": 45,
    "lightrain": 61, "rain": 63, "heavyrain": 65,
    "lightrainshowers": 80, "rainshowers": 81, "heavyrainshowers": 82,
    "lightsleet": 61, "sleet": 63, "heavysleet": 65,
    "lightsleetshowers": 80, "sleetshowers": 81, "heavysleetshowers": 82,
    "lightsnow": 71, "snow": 73, "heavysnow": 75,
    "lightssnowshowers": 85, "snowshowers": 86,
}


def met_to_wmo(symbol):
    if not symbol:
        return 3
    base = symbol
    for suffix in ("_day", "_night", "_polartwilight"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
    if "thunder" in base:
        return 95
    return MET_SYMBOL_MAP.get(base, 3)


def seventimer_to_wmo(weather, prec_type):
    base = (weather or "").strip()
    for suffix in ("day", "night"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
    code = {
        "clear": 0, "pcloudy": 1, "mcloudy": 2, "cloudy": 3, "humid": 45,
        "lightrain": 61, "rain": 63, "ishower": 80, "oshower": 81,
        "lightsnow": 71, "snow": 73, "rainsnow": 71, "ts": 95, "tsrain": 95,
    }.get(base, 3)
    pt = (prec_type or "").strip().lower()
    rain_codes = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
    snow_codes = {71, 73, 75, 77, 85, 86}
    if pt == "rain":
        return code if code in rain_codes else 80
    if pt == "snow":
        return code if code in snow_codes else 71
    return code


SEVENTIMER_WIND_MS = {1: 0.2, 2: 1.9, 3: 4.5, 4: 6.8, 5: 9.4, 6: 12.4, 7: 15.6}
SEVENTIMER_PREC_MM = {0: 0.0, 1: 0.6, 2: 2.5, 3: 7.0, 4: 13.0, 5: 23.0, 6: 40.0, 7: 60.0, 8: 87.5}
SEVENTIMER_DIR = {
    "N": 0.0, "NNE": 22.5, "NE": 45.0, "ENE": 67.5, "E": 90.0, "ESE": 112.5,
    "SE": 135.0, "SSE": 157.5, "S": 180.0, "SSW": 202.5, "SW": 225.0,
    "WSW": 247.5, "W": 270.0, "WNW": 292.5, "NW": 315.0, "NNW": 337.5,
}


def severity(code):
    """天気の悪さの順位（その日の代表天気を選ぶとき用。アプリ側と同一）。"""
    table = {
        0: 0, 1: 1, 2: 2, 3: 3, 45: 4, 48: 4, 51: 5, 53: 5, 55: 5, 56: 5,
        57: 5, 80: 6, 81: 6, 61: 7, 63: 8, 82: 8, 65: 9, 66: 9, 67: 9,
        85: 10, 86: 10, 71: 11, 73: 12, 77: 12, 75: 13, 95: 14, 96: 15,
        99: 15,
    }
    return table.get(code, 3)


def r1(value):
    return None if value is None else round(float(value), 1)


def haversine_km(lat1, lon1, lat2, lon2):
    p = math.pi / 180.0
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p)
         * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))

# ---------------------------------------------------------------- 気象庁

class JmaData:
    """気象庁の予報（地域ごと）とアメダス観測（全地点共通で1回だけ取得）。"""

    def __init__(self):
        self.forecast_cache = {}
        self.forecast_failed = set()
        self.raw_cache = {}
        self.raw_failed = set()
        self.blocks_cache = {}
        self.amedas_stations = None
        self.amedas_map = None
        self.amedas_time = None
        self.ok = False

    def load_amedas(self):
        table = fetch_json("https://www.jma.go.jp/bosai/amedas/const/amedastable.json")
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
        latest = fetch_text("https://www.jma.go.jp/bosai/amedas/data/latest_time.txt")
        moment = datetime.fromisoformat(latest)
        map_url = ("https://www.jma.go.jp/bosai/amedas/data/map/"
                   + moment.strftime("%Y%m%d%H%M%S") + ".json")
        self.amedas_map = fetch_json(map_url)
        self.amedas_stations = stations
        self.amedas_time = moment.isoformat()
        self.ok = True

    def _raw_forecast(self, office_code):
        """予報JSONの生データを府県予報区ごとに1回だけ取る。"""
        if office_code in self.raw_cache:
            return self.raw_cache[office_code]
        if office_code in self.raw_failed:
            return None
        try:
            raw = fetch_json(
                "https://www.jma.go.jp/bosai/forecast/data/forecast/"
                + office_code + ".json")
        except Exception:
            self.raw_failed.add(office_code)
            return None
        self.raw_cache[office_code] = raw
        return raw

    def forecast(self, office_code, area_code=None, temps_area_code=None):
        cache_key = (office_code, area_code, temps_area_code)
        if cache_key in self.forecast_cache:
            return self.forecast_cache[cache_key]
        if cache_key in self.forecast_failed:
            return None
        raw = self._raw_forecast(office_code)
        if raw is None:
            self.forecast_failed.add(cache_key)
            return None
        try:
            parsed = parse_jma_forecast(raw, area_code, temps_area_code)
        except Exception:
            self.forecast_failed.add(cache_key)
            return None
        self.forecast_cache[cache_key] = parsed
        return parsed

    def pops_blocks(self, office_code, area_code=None):
        """短期予報の降水確率（6時間区間）。時間別の補完用。"""
        cache_key = (office_code, area_code)
        if cache_key in self.blocks_cache:
            return self.blocks_cache[cache_key]
        raw = self._raw_forecast(office_code)
        blocks = parse_jma_pops_blocks(raw, area_code) if raw else []
        self.blocks_cache[cache_key] = blocks
        return blocks

    def observation(self, lat, lon):
        """最寄りのアメダス観測点の現在値。60km以内に無ければ None。"""
        if not self.amedas_stations or not self.amedas_map:
            return None
        best = None
        best_dist = 60.0
        for st in self.amedas_stations:
            entry = self.amedas_map.get(st["code"])
            if not entry or not entry.get("temp") or entry["temp"][0] is None:
                continue
            dist = haversine_km(lat, lon, st["latitude"], st["longitude"])
            if dist < best_dist:
                best = (st, entry)
                best_dist = dist
        if best is None:
            return None
        st, entry = best

        def val(key):
            item = entry.get(key)
            return item[0] if item and item[0] is not None else None

        wind_dir_code = val("windDirection")
        wind_dir = None
        if wind_dir_code is not None and 1 <= int(wind_dir_code) <= 16:
            wind_dir = (int(wind_dir_code) * 22.5) % 360.0
        wind_ms = val("wind")
        humidity = val("humidity")
        return {
            "station_code": st["code"],
            "observed_at": self.amedas_time,
            "temp_c": val("temp"),
            "humidity_pct": int(humidity) if humidity is not None else None,
            "wind_speed_kmh": r1(wind_ms * 3.6) if wind_ms is not None else None,
            "wind_direction_deg": wind_dir,
        }


def _series_with(time_series, key):
    for ts in time_series:
        areas = ts.get("areas") or []
        if areas and key in areas[0]:
            return ts
    return None


def _pick_area(ts, key, area_code):
    """系列の中から、エリアコードが一致するエリアを選ぶ（無ければ先頭）。"""
    areas = ts.get("areas") or []
    if area_code:
        for area in areas:
            if (area.get("area") or {}).get("code") == area_code:
                return area
    return areas[0] if areas else {}


def parse_jma_forecast(raw, area_code=None, temps_area_code=None):
    """予報JSON → {日付文字列: {weather_code, jma_code, pop_max, temp_max, temp_min}}"""
    report = raw[0]
    published = datetime.fromisoformat(report["reportDatetime"])
    published_date = published.date()
    time_series = report.get("timeSeries") or []
    days = {}

    def day_entry(date_str):
        return days.setdefault(date_str, {
            "weather_code": None, "jma_weather_code": None,
            "precip_prob_max_pct": None, "temp_max_c": None, "temp_min_c": None,
        })

    weather_series = _series_with(time_series, "weatherCodes")
    if weather_series:
        codes = _pick_area(weather_series, "weatherCodes", area_code).get("weatherCodes") or []
        for i, define in enumerate(weather_series.get("timeDefines") or []):
            if i >= len(codes):
                break
            date_str = datetime.fromisoformat(define).date().isoformat()
            entry = day_entry(date_str)
            entry["jma_weather_code"] = str(codes[i])
            entry["weather_code"] = jma_to_wmo(codes[i])

    pops_series = _series_with(time_series, "pops")
    if pops_series:
        pops = _pick_area(pops_series, "pops", area_code).get("pops") or []
        for i, define in enumerate(pops_series.get("timeDefines") or []):
            if i >= len(pops):
                break
            try:
                value = int(str(pops[i]).strip())
            except (TypeError, ValueError):
                continue
            date_str = datetime.fromisoformat(define).date().isoformat()
            entry = day_entry(date_str)
            if entry["precip_prob_max_pct"] is None or value > entry["precip_prob_max_pct"]:
                entry["precip_prob_max_pct"] = value

    temps_series = _series_with(time_series, "temps")
    if temps_series:
        temps = _pick_area(temps_series, "temps", temps_area_code).get("temps") or []
        for i, define in enumerate(temps_series.get("timeDefines") or []):
            if i >= len(temps):
                break
            odt = datetime.fromisoformat(define)
            date_str = odt.date().isoformat()
            try:
                value = float(str(temps[i]).strip())
            except (TypeError, ValueError):
                continue
            entry = day_entry(date_str)
            if odt.hour == 9:
                entry["temp_max_c"] = value
            elif odt.hour == 0 and published_date < odt.date():
                # 発表日と同日の0時要素は、その日の最低気温ではない
                # （アプリ側 forecastTempsFor と同じ扱い）。
                entry["temp_min_c"] = value

    # 週間予報（raw[1]）の降水確率で、短期分が届かない日を補う。
    # 短期の pops は発表時点で今日・明日ぶんまでしか無く、明後日
    # 以降は週間予報だけが日別の降水確率を持っている（2026-12-28、
    # 西東京市で12/29以降の降水確率が全て欠けた件の対策）。
    # 週間分の天気コード・気温はエリア代表の性格が強いので取り
    # 込まず、降水確率だけを、短期分が無い日に限って使う。
    if len(raw) > 1 and isinstance(raw[1], dict):
        weekly_ts = raw[1].get("timeSeries") or []
        wpops_series = _series_with(weekly_ts, "pops")
        if wpops_series:
            wpops = _pick_area(wpops_series, "pops", area_code).get("pops") or []
            for i, define in enumerate(wpops_series.get("timeDefines") or []):
                if i >= len(wpops):
                    break
                try:
                    value = int(str(wpops[i]).strip())
                except (TypeError, ValueError):
                    continue
                date_str = datetime.fromisoformat(define).date().isoformat()
                entry = day_entry(date_str)
                if entry["precip_prob_max_pct"] is None:
                    entry["precip_prob_max_pct"] = value
    return days


def parse_jma_pops_blocks(raw, area_code=None):
    """短期予報の降水確率を6時間区間の列で返す（時間別の補完用）。

    戻り値は [(開始時刻, 終了時刻, 確率%)]。timeDefines は区間の
    開始時刻で、1区間は6時間。系列段に時間別の降水確率が無い
    地点で、気象庁の区間確率をそのまま時間別に写すために使う。
    """
    if not raw or not isinstance(raw[0], dict):
        return []
    time_series = raw[0].get("timeSeries") or []
    pops_series = _series_with(time_series, "pops")
    if not pops_series:
        return []
    pops = _pick_area(pops_series, "pops", area_code).get("pops") or []
    blocks = []
    for i, define in enumerate(pops_series.get("timeDefines") or []):
        if i >= len(pops):
            break
        try:
            value = int(str(pops[i]).strip())
        except (TypeError, ValueError):
            continue
        start = datetime.fromisoformat(define)
        blocks.append((start, start + timedelta(hours=6), value))
    return blocks

# ---------------------------------------------------------------- 時間別系列の取得元
# どの取得元も同じ形にそろえて返す:
# {
#   "source": 出どころID, "hour_step": 1 or 3,
#   "current": {temp_c, apparent_temp_c, weather_code, wind_speed_kmh,
#               wind_direction_deg, humidity_pct},
#   "hours":   [{time(datetime), temp_c, humidity_pct, wind_speed_kmh,
#                precip_prob_pct, precip_mm, weather_code, pressure_hpa}],
#   "daily":   {日付: {...}} または None（None のときは hours から集計する）
# }

def fetch_open_meteo(point):
    lat, lon = point["latitude"], point["longitude"]
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        "&current=temperature_2m,apparent_temperature,relative_humidity_2m,"
        "weather_code,wind_speed_10m,wind_direction_10m,pressure_msl,"
        "dew_point_2m"
        "&hourly=temperature_2m,precipitation_probability,precipitation,"
        "weather_code,relative_humidity_2m,wind_speed_10m,wind_direction_10m,"
        "dew_point_2m,pressure_msl"
        "&daily=weather_code,temperature_2m_max,temperature_2m_min,"
        "precipitation_probability_max,precipitation_sum,uv_index_max,"
        "wind_speed_10m_max,sunrise,sunset"
        # 日別は「今日から8日分」を出すため9日分取る（生成時刻が日付の
        # 境目に寄っても8日分が欠けないように1日余らせる）。
        # past_days=1 は前日の実績（前日差の材料）。時間別の出力は
        # build_point で従来どおり3日分に絞る
        "&timezone=Asia%2FTokyo&forecast_days=9&past_days=1"
    )
    raw = fetch_json(url)
    cur = raw.get("current") or {}
    current = {
        "temp_c": cur.get("temperature_2m"),
        "apparent_temp_c": cur.get("apparent_temperature"),
        "weather_code": cur.get("weather_code"),
        "wind_speed_kmh": cur.get("wind_speed_10m"),
        "wind_direction_deg": cur.get("wind_direction_10m"),
        "humidity_pct": cur.get("relative_humidity_2m"),
        "pressure_hpa": cur.get("pressure_msl"),
        "dew_point_c": cur.get("dew_point_2m"),
    }
    hourly = raw.get("hourly") or {}
    times = hourly.get("time") or []

    def col(name):
        return hourly.get(name) or [None] * len(times)

    temps = col("temperature_2m")
    probs = col("precipitation_probability")
    precs = col("precipitation")
    codes = col("weather_code")
    hums = col("relative_humidity_2m")
    winds = col("wind_speed_10m")
    wdirs = col("wind_direction_10m")
    dews = col("dew_point_2m")
    pressures = col("pressure_msl")
    hours = []
    for i, t in enumerate(times):
        hours.append({
            "time": datetime.fromisoformat(t).replace(tzinfo=JST),
            "temp_c": temps[i], "humidity_pct": hums[i],
            "wind_speed_kmh": winds[i], "precip_prob_pct": probs[i],
            "precip_mm": precs[i], "weather_code": codes[i],
            "wind_direction_deg": wdirs[i], "dew_point_c": dews[i],
            "pressure_hpa": pressures[i],
        })
    if not hours:
        raise ValueError("open-meteo: hourly is empty")
    daily = {}
    prev_daily = {}
    d = raw.get("daily") or {}
    dtimes = d.get("time") or []

    def dcol(name):
        return d.get(name) or [None] * len(dtimes)

    today_str = datetime.now(JST).date().isoformat()
    for i, date_str in enumerate(dtimes):
        entry = {
            "weather_code": dcol("weather_code")[i],
            "temp_max_c": dcol("temperature_2m_max")[i],
            "temp_min_c": dcol("temperature_2m_min")[i],
            "precip_prob_max_pct": dcol("precipitation_probability_max")[i],
            "precip_sum_mm": dcol("precipitation_sum")[i],
            "uv_index_max": dcol("uv_index_max")[i],
            "wind_speed_max_kmh": dcol("wind_speed_10m_max")[i],
            "sunrise": dcol("sunrise")[i],
            "sunset": dcol("sunset")[i],
            "humidity_avg_pct": None,  # 時間別から集計する
        }
        if date_str < today_str:
            # past_days で付いてくる前日分は、前日差の材料として分ける
            prev_daily[date_str] = entry
        else:
            daily[date_str] = entry
    return {"source": "open-meteo", "hour_step": 1, "current": current,
            "hours": hours, "daily": daily, "prev_daily": prev_daily}


def fetch_open_meteo_precip(point):
    """降水確率だけの補完取得（系列段に確率が無い地点用）。

    MET Norway と 7Timer! は降水確率を出さないため、その2段が
    系列段になった地点では確率が丸ごと欠ける（2026-12-28、西東京市
    で時間別・週間とも全欠けになった件の対策）。確率だけを
    Open-Meteo から取り直し、欠けている項目に限って埋める。
    戻り値: {"hourly": {epoch_ms: 確率%}, "daily": {日付: 最大確率%}}
    """
    lat, lon = point["latitude"], point["longitude"]
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        "&hourly=precipitation_probability"
        "&daily=precipitation_probability_max"
        "&timezone=Asia%2FTokyo&forecast_days=9"
    )
    raw = fetch_json(url)
    hourly = {}
    h = raw.get("hourly") or {}
    times = h.get("time") or []
    probs = h.get("precipitation_probability") or [None] * len(times)
    for i, t in enumerate(times):
        if i < len(probs) and probs[i] is not None:
            ms = int(datetime.fromisoformat(t)
                     .replace(tzinfo=JST).timestamp() * 1000)
            hourly[ms] = probs[i]
    daily = {}
    d = raw.get("daily") or {}
    dtimes = d.get("time") or []
    dprobs = d.get("precipitation_probability_max") or [None] * len(dtimes)
    for i, date_str in enumerate(dtimes):
        if i < len(dprobs) and dprobs[i] is not None:
            daily[date_str] = dprobs[i]
    if not hourly and not daily:
        raise ValueError("open-meteo precip: empty")
    return {"hourly": hourly, "daily": daily}


def _ow_fetch_json(url):
    global _ow_last_call, _ow_blocked
    if _ow_blocked:
        raise ValueError("openweather: skipped after rate-limit/block response")
    wait = OW_MIN_INTERVAL - (time.monotonic() - _ow_last_call)
    if wait > 0:
        time.sleep(wait)
    _ow_last_call = time.monotonic()
    try:
        return fetch_json(url)
    except urllib.error.HTTPError as e:
        if e.code in (401, 429):
            # ブロック/上限に達したら、この実行では以後呼ばず次の段へ回す。
            _ow_blocked = True
        raise


def fetch_openweather(point, api_key):
    lat, lon = point["latitude"], point["longitude"]
    base = "https://api.openweathermap.org/data/2.5"
    cur_raw = _ow_fetch_json(f"{base}/weather?lat={lat}&lon={lon}"
                             f"&appid={api_key}&units=metric")
    fc_raw = _ow_fetch_json(f"{base}/forecast?lat={lat}&lon={lon}"
                            f"&appid={api_key}&units=metric")
    main = cur_raw.get("main") or {}
    wind = cur_raw.get("wind") or {}
    weather0 = (cur_raw.get("weather") or [{}])[0]
    current = {
        "temp_c": main.get("temp"),
        "apparent_temp_c": main.get("feels_like"),
        "weather_code": openweather_to_wmo(weather0.get("id", -1)),
        "wind_speed_kmh": r1(wind.get("speed", 0) * 3.6) if wind.get("speed") is not None else None,
        "wind_direction_deg": wind.get("deg"),
        "humidity_pct": main.get("humidity"),
        "pressure_hpa": main.get("pressure"),
        "dew_point_c": None,  # このAPIの現在値には露点が無い
    }
    hours = []
    for item in fc_raw.get("list") or []:
        moment = datetime.fromtimestamp(item["dt"], tz=timezone.utc).astimezone(JST)
        m = item.get("main") or {}
        w = item.get("wind") or {}
        wid = ((item.get("weather") or [{}])[0]).get("id", -1)
        rain = (item.get("rain") or {}).get("3h", 0.0) or 0.0
        snow = (item.get("snow") or {}).get("3h", 0.0) or 0.0
        pop = item.get("pop")
        hours.append({
            "time": moment,
            "temp_c": m.get("temp"),
            "humidity_pct": m.get("humidity"),
            "wind_speed_kmh": r1(w.get("speed", 0) * 3.6) if w.get("speed") is not None else None,
            "precip_prob_pct": int(round(pop * 100)) if pop is not None else None,
            "precip_mm": rain + snow,
            "weather_code": openweather_to_wmo(wid),
            "pressure_hpa": m.get("pressure"),
            "temp_max_c": m.get("temp_max"),
            "temp_min_c": m.get("temp_min"),
        })
    if not hours:
        raise ValueError("openweather: forecast list is empty")
    return {"source": "openweather", "hour_step": 3, "current": current,
            "hours": hours, "daily": None}


def fetch_met_norway(point):
    lat, lon = point["latitude"], point["longitude"]
    url = ("https://api.met.no/weatherapi/locationforecast/2.0/compact"
           f"?lat={lat}&lon={lon}")
    raw = fetch_json(url)
    series = ((raw.get("properties") or {}).get("timeseries")) or []
    hours = []
    current = None
    for entry in series:
        moment = datetime.fromisoformat(
            entry["time"].replace("Z", "+00:00")).astimezone(JST)
        data = entry.get("data") or {}
        instant = (data.get("instant") or {}).get("details") or {}
        nxt = data.get("next_1_hours") or data.get("next_6_hours") or {}
        ndetails = nxt.get("details") or {}
        symbol = (nxt.get("summary") or {}).get("symbol_code")
        wind_ms = instant.get("wind_speed")
        item = {
            "time": moment,
            "temp_c": instant.get("air_temperature"),
            "humidity_pct": instant.get("relative_humidity"),
            "wind_speed_kmh": r1(wind_ms * 3.6) if wind_ms is not None else None,
            "precip_prob_pct": None,  # compact には降水確率が無い
            "precip_mm": ndetails.get("precipitation_amount"),
            "weather_code": met_to_wmo(symbol),
            "uv_index": instant.get("ultraviolet_index_clear_sky"),
            "wind_direction_deg": instant.get("wind_from_direction"),
            "dew_point_c": instant.get("dew_point_temperature"),
            "pressure_hpa": instant.get("air_pressure_at_sea_level"),
        }
        hours.append(item)
        if current is None:
            current = {
                "temp_c": item["temp_c"],
                "apparent_temp_c": None,
                "weather_code": item["weather_code"],
                "wind_speed_kmh": item["wind_speed_kmh"],
                "wind_direction_deg": instant.get("wind_from_direction"),
                "humidity_pct": item["humidity_pct"],
                "pressure_hpa": instant.get("air_pressure_at_sea_level"),
                "dew_point_c": item["dew_point_c"],
            }
    if not hours or current is None:
        raise ValueError("met-norway: timeseries is empty")
    return {"source": "met-norway", "hour_step": 1, "current": current,
            "hours": hours, "daily": None}


def fetch_7timer(point):
    lat, lon = point["latitude"], point["longitude"]
    url = ("https://www.7timer.info/bin/api.pl"
           f"?lon={lon}&lat={lat}&product=civil&output=json")
    raw = fetch_json(url)
    init = raw.get("init")  # "YYYYMMDDHH" (UTC)
    if not init:
        raise ValueError("7timer: init is missing")
    base = datetime.strptime(init, "%Y%m%d%H").replace(tzinfo=timezone.utc)
    hours = []
    current = None
    for item in raw.get("dataseries") or []:
        moment = (base + timedelta(hours=item.get("timepoint", 0))).astimezone(JST)
        wind = item.get("wind10m") or {}
        speed = SEVENTIMER_WIND_MS.get(wind.get("speed", 1), 20.0)
        rh_text = str(item.get("rh2m", "")).replace("%", "")
        humidity = None
        if rh_text:
            nums = [int(x) for x in rh_text.split("-") if x.strip().lstrip("-").isdigit()]
            if nums:
                humidity = int(round(sum(nums) / len(nums)))
        entry = {
            "time": moment,
            "temp_c": item.get("temp2m"),
            "humidity_pct": humidity,
            "wind_speed_kmh": r1(speed * 3.6),
            "precip_prob_pct": None,  # 7Timer! には降水確率が無い
            "precip_mm": SEVENTIMER_PREC_MM.get(item.get("prec_amount", 0), 120.0),
            "weather_code": seventimer_to_wmo(item.get("weather"), item.get("prec_type")),
            "wind_direction_deg": SEVENTIMER_DIR.get(wind.get("direction")),
        }
        hours.append(entry)
        if current is None:
            current = {
                "temp_c": entry["temp_c"],
                "apparent_temp_c": None,
                "weather_code": entry["weather_code"],
                "wind_speed_kmh": entry["wind_speed_kmh"],
                "wind_direction_deg": entry["wind_direction_deg"],
                "humidity_pct": entry["humidity_pct"],
            }
    if not hours:
        raise ValueError("7timer: dataseries is empty")
    return {"source": "7timer", "hour_step": 3, "current": current,
            "hours": hours, "daily": None}

# ---------------------------------------------------------------- 組み立て

def aggregate_daily(hours):
    """時間別から日別を集計する（予備段用。アプリ側の集計と同じ考え方）。"""
    by_date = {}
    for h in hours:
        by_date.setdefault(h["time"].date().isoformat(), []).append(h)
    daily = {}
    for date_str, items in by_date.items():
        temps = [h["temp_c"] for h in items if h.get("temp_c") is not None]
        tmax = [h.get("temp_max_c") for h in items if h.get("temp_max_c") is not None]
        tmin = [h.get("temp_min_c") for h in items if h.get("temp_min_c") is not None]
        probs = [h["precip_prob_pct"] for h in items if h.get("precip_prob_pct") is not None]
        precs = [h["precip_mm"] for h in items if h.get("precip_mm") is not None]
        winds = [h["wind_speed_kmh"] for h in items if h.get("wind_speed_kmh") is not None]
        hums = [h["humidity_pct"] for h in items if h.get("humidity_pct") is not None]
        uvs = [h["uv_index"] for h in items if h.get("uv_index") is not None]
        codes = [h["weather_code"] for h in items if h.get("weather_code") is not None]
        daily[date_str] = {
            "weather_code": max(codes, key=severity) if codes else None,
            "temp_max_c": max(tmax) if tmax else (max(temps) if temps else None),
            "temp_min_c": min(tmin) if tmin else (min(temps) if temps else None),
            "precip_prob_max_pct": max(probs) if probs else None,
            "precip_sum_mm": r1(sum(precs)) if precs else None,
            "uv_index_max": max(uvs) if uvs else None,
            "wind_speed_max_kmh": max(winds) if winds else None,
            "humidity_avg_pct": int(round(sum(hums) / len(hums))) if hums else None,
        }
    return daily


def build_day(date_str, series_daily, series_source, jma_days):
    """日別1日分。気象庁が持っている項目は気象庁を正とし、欠けは系列段で補う。"""
    base = dict(series_daily.get(date_str) or {})
    fields = ["weather_code", "temp_max_c", "temp_min_c", "precip_prob_max_pct",
              "precip_sum_mm", "uv_index_max", "wind_speed_max_kmh",
              "humidity_avg_pct"]
    day = {"date": date_str}
    sources = {}
    for f in fields:
        day[f] = base.get(f)
        if base.get(f) is not None:
            sources[f] = series_source
    jma = (jma_days or {}).get(date_str)
    if jma:
        day["jma_weather_code"] = jma.get("jma_weather_code")
        for f in ("weather_code", "precip_prob_max_pct", "temp_max_c", "temp_min_c"):
            if jma.get(f) is not None:
                day[f] = jma[f]
                sources[f] = "jma"
    else:
        day["jma_weather_code"] = None
    for f in ("temp_max_c", "temp_min_c", "precip_sum_mm", "uv_index_max",
              "wind_speed_max_kmh"):
        day[f] = r1(day[f])
    # 日の出・日の入（v1.0.68）：出どころは Open-Meteo 固定
    for f in ("sunrise", "sunset"):
        day[f] = base.get(f)
        if base.get(f) is not None:
            sources[f] = "open-meteo"
    day["field_sources"] = sources
    return day


def build_warnings(point, warnings_map, carried):
    """地点の警報・注意報ブロックを作る。

    warnings_map: 一次細分区域コード → 発表状況（fetch_warnings の結果）。
    carried: 取得失敗時に引き継ぐ前回の warnings ブロック（鮮度条件を
    満たす場合のみ呼び出し側が渡す）。引き継いだ場合は carried_over を
    立て、アプリ側が古さに気づけるようにする。
    値（名前・状態・付加事項・見出し文）は電文の原文のまま。
    """
    note = ("気象庁が発表した警報・注意報を、一次細分区域ごとに"
            "切り出して表示しています（編集：Studio Taiju）")
    area_code = point.get("jma_area_code")
    info = (warnings_map or {}).get(area_code)
    if info is not None:
        return {
            "area_code": area_code,
            "area_name": info["area_name"],
            "issued_at": info["issued_at"],
            "office": info["office"],
            "headline": info["headline"],
            "items": info["items"],
            "source": "jma-warning",
            "carried_over": False,
            "note": note,
        }
    if carried is not None:
        out = dict(carried)
        out["carried_over"] = True
        return out
    return {
        "area_code": area_code,
        "area_name": None,
        "issued_at": None,
        "office": None,
        "headline": None,
        "items": [],
        "source": "jma-warning",
        "carried_over": False,
        "note": note,
    }


def build_point(point, jma, series, now, warnings_map=None,
                carried_warnings=None, precip_fill=None):
    today = now.date()
    tomorrow = today + timedelta(days=1)
    day_after = today + timedelta(days=2)
    series_daily = series["daily"]
    if series_daily is None:
        series_daily = aggregate_daily(series["hours"])
    else:
        # Open-Meteo の日別には湿度の平均が無いため、時間別から補う
        # （補うのは「平均」という集計だけで、数字の作り替えはしない）。
        agg = aggregate_daily(series["hours"])
        for date_str, d in series_daily.items():
            if d.get("humidity_avg_pct") is None and date_str in agg:
                d["humidity_avg_pct"] = agg[date_str]["humidity_avg_pct"]
    jma_days = jma.forecast(point["jma_office_code"], point.get("jma_area_code"),
                            point.get("jma_temps_area_code")) if jma else None

    # 現在値: アメダス観測（気象庁）があれば気温・湿度・風を優先し、
    # 体感温度と天気コードは系列段のものを使う。
    obs = jma.observation(point["latitude"], point["longitude"]) if jma else None
    cur = dict(series["current"])
    cur_sources = {k: series["source"] for k, v in cur.items() if v is not None}
    current = {
        "temp_c": r1(cur.get("temp_c")),
        "apparent_temp_c": r1(cur.get("apparent_temp_c")),
        "weather_code": cur.get("weather_code"),
        "wind_speed_kmh": r1(cur.get("wind_speed_kmh")),
        "wind_direction_deg": cur.get("wind_direction_deg"),
        "humidity_pct": cur.get("humidity_pct"),
        "pressure_hpa": r1(cur.get("pressure_hpa")),
        "dew_point_c": r1(cur.get("dew_point_c")),
        "observed_at": None,
        "amedas_station_code": None,
    }
    if obs:
        current["observed_at"] = obs["observed_at"]
        current["amedas_station_code"] = obs["station_code"]
        for field, key in (("temp_c", "temp_c"), ("humidity_pct", "humidity_pct"),
                           ("wind_speed_kmh", "wind_speed_kmh"),
                           ("wind_direction_deg", "wind_direction_deg")):
            if obs.get(key) is not None:
                current[field] = obs[key]
                cur_sources[field] = "jma"
    current["field_sources"] = cur_sources

    start = datetime(today.year, today.month, today.day, tzinfo=JST)
    end = start + timedelta(days=3)
    # 降水確率の補完材料。系列段に確率が無い地点では、時間別は
    # Open-Meteo の補完取得（precip_fill）を優先し、それも無い
    # 時間は気象庁の6時間区間の確率で埋める（どちらも実在する
    # 予報値で、無い時間を「0%」と偽ることはしない）。
    extra_used = set()
    jma_blocks = []
    if any(h.get("precip_prob_pct") is None for h in series["hours"]):
        if jma is not None:
            jma_blocks = jma.pops_blocks(point["jma_office_code"],
                                         point.get("jma_area_code"))
    hourly_out = []
    for h in series["hours"]:
        if not (start <= h["time"] < end):
            continue
        prob = h.get("precip_prob_pct")
        if prob is None and precip_fill:
            prob = precip_fill["hourly"].get(
                int(h["time"].timestamp() * 1000))
            if prob is not None:
                extra_used.add("open-meteo")
        if prob is None:
            for b_start, b_end, b_value in jma_blocks:
                if b_start <= h["time"] < b_end:
                    prob = b_value
                    extra_used.add("jma")
                    break
        hourly_out.append({
            "time": h["time"].isoformat(),
            "temp_c": r1(h.get("temp_c")),
            "humidity_pct": h.get("humidity_pct"),
            "wind_speed_kmh": r1(h.get("wind_speed_kmh")),
            "wind_direction_deg": h.get("wind_direction_deg"),
            "dew_point_c": r1(h.get("dew_point_c")),
            "pressure_hpa": r1(h.get("pressure_hpa")),
            "precip_prob_pct": prob,
            "precip_mm": r1(h.get("precip_mm")),
            "weather_code": h.get("weather_code"),
            "source": series["source"],
        })

    # 日別は今日から8日分を「days」配列で出す（アプリの「1週間の予報」は
    # 今日を除いた7日分を表示するため、材料は今日＋7日が要る）。
    # 従来の today／tomorrow／day_after_tomorrow の
    # 3キーは、古い読み手のために同じ中身で残す
    day_list = [
        build_day((today + timedelta(days=i)).isoformat(),
                  series_daily, series["source"], jma_days)
        for i in range(8)
    ]
    # 日別の降水確率が系列段にも気象庁（短期＋週間）にも無い日は、
    # Open-Meteo の補完取得で埋める（+7日目など、週間予報の
    # 末尾より先の日が残るため）。
    if precip_fill:
        for day in day_list:
            if day.get("precip_prob_max_pct") is None:
                fill = precip_fill["daily"].get(day["date"])
                if fill is not None:
                    day["precip_prob_max_pct"] = fill
                    day["field_sources"]["precip_prob_max_pct"] = \
                        "open-meteo"
                    extra_used.add("open-meteo")
    # 前日との差（最高・最低）。最終値（気象庁の上書き後）同士で引く。
    # 今日の前日は、取得元が前日分を持っている場合だけ付く
    # （Open-Meteo の past_days。それ以外の段では今日分は None）。
    prev_daily = series.get("prev_daily") or {}
    yesterday_str = (today - timedelta(days=1)).isoformat()
    prev_for_first = prev_daily.get(yesterday_str) or {}
    for i, day in enumerate(day_list):
        prev = day_list[i - 1] if i > 0 else prev_for_first
        for f, diff_f in (("temp_max_c", "temp_max_prev_diff_c"),
                          ("temp_min_c", "temp_min_prev_diff_c")):
            if day.get(f) is not None and prev.get(f) is not None:
                day[diff_f] = r1(day[f] - prev[f])
            else:
                day[diff_f] = None
    days = {
        "today": day_list[0],
        "tomorrow": day_list[1],
        "day_after_tomorrow": day_list[2],
    }
    used = set(cur_sources.values()) | {series["source"]} | extra_used
    for d in day_list:
        used |= set(d["field_sources"].values())

    return {
        "format_version": 1,
        "generated_at": now.isoformat(),
        "generated_at_epoch_ms": int(now.timestamp() * 1000),
        "point": {
            "id": point["id"], "name": point["name"],
            "prefecture": point["prefecture"],
            "latitude": point["latitude"], "longitude": point["longitude"],
            "jma_office_code": point["jma_office_code"],
        },
        "sources_used": sorted(used),
        "attributions": [ATTRIBUTIONS[s] for s in
                         ["jma", "open-meteo", "openweather", "met-norway", "7timer"]
                         if s in used],
        "current": current,
        "warnings": build_warnings(point, warnings_map, carried_warnings),
        "today": days["today"],
        "tomorrow": days["tomorrow"],
        "day_after_tomorrow": days["day_after_tomorrow"],
        "days": day_list,
        "hourly": hourly_out,
        "hourly_step_hours": series["hour_step"],
    }


# ---------------------------------------------------------------- 実行

def parse_tier(argv):
    """--tier {1,2,all} を読む（既定は all = 全地点）。"""
    tier = "all"
    args = list(argv)
    while args:
        arg = args.pop(0)
        if arg == "--tier" and args:
            tier = args.pop(0)
        elif arg.startswith("--tier="):
            tier = arg.split("=", 1)[1]
    if tier not in ("1", "2", "all"):
        raise SystemExit(f"invalid --tier: {tier}")
    return tier


def main(argv=None):
    tier = parse_tier(sys.argv[1:] if argv is None else argv)
    now = datetime.now(JST).replace(microsecond=0)
    with open(POINTS_DEF, encoding="utf-8") as f:
        points_all = json.load(f)
    if tier == "all":
        points = points_all
    else:
        points = [p for p in points_all if p.get("tier", 1) == int(tier)]
    print(f"tier={tier}: processing {len(points)} of "
          f"{len(points_all)} points")
    os.makedirs(POINTS_DIR, exist_ok=True)
    api_key = os.environ.get("OPENWEATHER_API_KEY", "").strip()

    source_stats = {
        "jma": {"attempted": 0, "ok": 0},
        "open-meteo": {"attempted": 0, "ok": 0},
        "openweather": {"attempted": 0, "ok": 0},
        "met-norway": {"attempted": 0, "ok": 0},
        "7timer": {"attempted": 0, "ok": 0},
    }

    jma = JmaData()
    try:
        jma.load_amedas()
    except Exception as e:
        print(f"[warn] amedas load failed: {e}", file=sys.stderr)
        jma = JmaData()  # 予報だけでも使う

    # 警報・注意報は全地点共通で1回だけ取得する。取得に失敗した
    # 府県予報区の地点は、前回ファイルの警報を引き継ぐ（鮮度条件つき。
    # build_point へ carried として渡す）。フィード全体の取得失敗時は
    # 全地点が引き継ぎ対象になる。
    warnings_map = None
    warnings_failed_offices = set()
    warnings_all_failed = False
    if fetch_warnings is not None:
        try:
            warnings_map, failed_offices = fetch_warnings()
            warnings_failed_offices = set(failed_offices)
        except Exception as e:
            print(f"[warn] warnings fetch failed: {e}", file=sys.stderr)
            warnings_all_failed = True

    results = {}
    warnings_stats = {"active": 0, "carried": 0}
    for point in points:
        pid = point["id"]
        # 保険の連なり: Open-Meteo → MET Norway → OpenWeather → 7Timer!
        # （気象庁は日別・現在値の正本として並行に使い、欠けを補う）
        # MET Norway（1時間刻み）を OpenWeather（3時間刻み）より先に
        # 試す。2026-12-26順序変更（同日11時の回で OpenWeather に落ちた
        # 地点の時間別予報が3時間刻みになった件を受けた変更）。
        series = None
        attempts = [("open-meteo", lambda: fetch_open_meteo(point))]
        attempts.append(("met-norway", lambda: fetch_met_norway(point)))
        if api_key:
            attempts.append(("openweather", lambda: fetch_openweather(point, api_key)))
        attempts.append(("7timer", lambda: fetch_7timer(point)))
        for name, fn in attempts:
            source_stats[name]["attempted"] += 1
            try:
                series = fn()
                source_stats[name]["ok"] += 1
                break
            except Exception as e:
                print(f"[warn] {pid}: {name} failed: {e}", file=sys.stderr)
                # Open-Meteo の 429（短時間の絞り）は、少し待てば通る
                # ことが多い。第2段の追加で1回の実行が長くなり、途中で
                # 絞りに当たる可能性が上がったため、保険段へ落ちる前に
                # 1回だけ待って取り直す（2026-12-27 の手元検証で、
                # 絞りが集中すると後段の保険まで連鎖的に失敗し、地点が
                # 丸ごと落ちることを確認したための対策）。
                if name == "open-meteo" and "429" in str(e):
                    print(f"[warn] {pid}: open-meteo 429 -> wait 30s"
                          " and retry once", file=sys.stderr)
                    time.sleep(30)
                    try:
                        series = fn()
                        source_stats[name]["ok"] += 1
                        break
                    except Exception as e2:
                        print(f"[warn] {pid}: open-meteo retry failed:"
                              f" {e2}", file=sys.stderr)
        jma_days = jma.forecast(point["jma_office_code"],
                                point.get("jma_area_code"),
                                point.get("jma_temps_area_code"))
        if jma_days is not None:
            source_stats["jma"]["ok"] += 1
        source_stats["jma"]["attempted"] += 1

        out_path = os.path.join(POINTS_DIR, pid + ".json")
        if series is None:
            # 全部だめな地点は空で上書きせず、前回のファイルを残す。
            results[pid] = "kept_previous" if os.path.exists(out_path) else "failed"
            print(f"[warn] {pid}: all sources failed -> {results[pid]}",
                  file=sys.stderr)
            continue
        carried_warnings = None
        if warnings_all_failed or \
                point["jma_office_code"] in warnings_failed_offices:
            # 警報が取れなかった地点は、前回の警報を最大2時間まで
            # 引き継ぐ（解除を取りこぼして古い警報を出し続けないため、
            # 古いものは引き継がず「発表なし」側に倒す）。
            if os.path.exists(out_path):
                try:
                    with open(out_path, encoding="utf-8") as f:
                        prev_doc = json.load(f)
                    prev_gen = prev_doc.get("generated_at_epoch_ms") or 0
                    age_ms = int(now.timestamp() * 1000) - prev_gen
                    if 0 <= age_ms <= 2 * 3600 * 1000:
                        carried_warnings = prev_doc.get("warnings")
                except Exception:
                    carried_warnings = None
        # 系列段に降水確率が無い段（MET Norway・7Timer!）では、
        # 確率だけ Open-Meteo から補完取得する。失敗しても生成は
        # 続け、埋められなかった項目は欠けたまま出す（0% とは
        # 偽らない）。
        precip_fill = None
        if series["source"] in ("met-norway", "7timer"):
            try:
                precip_fill = fetch_open_meteo_precip(point)
            except Exception as e:
                print(f"[warn] {pid}: open-meteo precip fill failed: {e}",
                      file=sys.stderr)
        doc = build_point(point, jma, series, now,
                          warnings_map, carried_warnings,
                          precip_fill=precip_fill)
        if doc["warnings"]["items"]:
            warnings_stats["active"] += 1
        if doc["warnings"].get("carried_over"):
            warnings_stats["carried"] += 1
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
            f.write("\n")
        results[pid] = "ok"

    # 一覧は全地点ぶんを作る（今回の実行で生成しなかった地点も、
    # ファイルが残っていれば載せる）。tier=2 の実行では一覧には触らない
    # （tier=1 の毎時実行が作り直す。2つの実行が同じファイルを書き合って
    # 保存が競合するのを避けるため）。
    if tier != "2":
        index_points = []
        for point in points_all:
            if os.path.exists(os.path.join(POINTS_DIR, point["id"] + ".json")):
                index_points.append({
                    "id": point["id"], "name": point["name"],
                    "prefecture": point["prefecture"],
                    "latitude": point["latitude"],
                    "longitude": point["longitude"],
                    "file": f"points/{point['id']}.json",
                })
        index = {
            "format_version": 1,
            "generated_at": now.isoformat(),
            "generated_at_epoch_ms": int(now.timestamp() * 1000),
            "points": index_points,
        }
        with open(os.path.join(DATA_DIR, "points.json"), "w",
                  encoding="utf-8") as f:
            json.dump(index, f, ensure_ascii=False, indent=1)
            f.write("\n")

    def source_status(name):
        s = source_stats[name]
        if name == "openweather" and not api_key:
            return "skipped_no_key"
        if s["attempted"] == 0:
            return "not_attempted"
        if s["ok"] == s["attempted"]:
            return "ok"
        if s["ok"] > 0:
            return "partial"
        return "failed"

    ok_count = sum(1 for v in results.values() if v == "ok")
    kept_count = sum(1 for v in results.values() if v == "kept_previous")
    status = {
        "format_version": 1,
        "tier": tier,
        "generated_at": now.isoformat(),
        "generated_at_epoch_ms": int(now.timestamp() * 1000),
        "run_result": "ok" if ok_count > 0 else "failed",
        "points_total": len(points),
        "points_ok": ok_count,
        "points_kept_previous": kept_count,
        "points_failed": len(points) - ok_count - kept_count,
        "points_detail": results,
        "warnings": {
            "points_active": warnings_stats["active"],
            "points_carried_over": warnings_stats["carried"],
            "fetch_failed": warnings_all_failed,
            "failed_offices": sorted(warnings_failed_offices),
        },
        "sources_status": {name: source_status(name) for name in source_stats},
        "sources_detail": source_stats,
    }
    # tier=2 の実行は status.json に触らず、専用の状態ファイルに書く
    # （見張りは status.json の鮮度で全体生成の生存を見るため）。
    status_name = "status_tier2.json" if tier == "2" else "status.json"
    with open(os.path.join(DATA_DIR, status_name), "w",
              encoding="utf-8") as f:
        json.dump(status, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"done: ok={ok_count} kept={kept_count} "
          f"failed={status['points_failed']} sources={status['sources_status']}")
    return 0 if (ok_count + kept_count) > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
