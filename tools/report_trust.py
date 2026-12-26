#!/usr/bin/env python3
"""利用者報告の信頼度（重み）の計算（2026-12-26、信頼度の仕組みラインで新設）。

役割：空色もよう「いまの空を報告」について、報告者（匿名 uid）ごとの
信頼度を集計し、verify_forecast.py の重み付け集計が使う重み表を作る。
画面には出さない内部専用の仕組み。

見分け方（3つの軸、強い順に使う。1報告につき評価は1回だけ）：
1. 実測との一致（主軸）：その地点に紐づくアメダス観測点の実測
   （archive/actuals_archive.jsonl、その時間の降水量 0.5mm 以上＝雨）と
   報告の雨の有無が合っていたか。重み 1.0/件。
2. 他の報告との一致（副軸）：アメダスが無い地点×時間では、同じ
   地点×時間の「自分以外の報告」が3件以上あり、その 75% 以上が
   同じ側のときだけ、その多数側を仮の真値として照合する。重み 0.5/件。
3. 継続性：評価できた件数そのものが信頼の土台になる（下記の未評価の扱い）。

歯止め：
- 時間減衰：評価は半減期30日で薄まる（古い実績だけでは信頼が続かない）。
- 未評価：減衰後の評価件数が 5.0 未満の uid は「未評価」で重み 1.0
  （単発や少数では信頼を上げも下げもしない）。
- 同じ uid × 地点 × 時間の評価は最初の1件だけ（同じ時間に連投して
  実績を稼げない）。
- 事前分布つきの平滑化：score = (一致 + 3) / (評価 + 6)。
  実績が無い uid は 0.5 から始まり、件数が増えるほど実績どおりに動く。
- uid の無い報告（v1.0.4 以前）は誰のものか分からないため、
  信頼度の蓄積には使わない（集計側では重み 1.0 の匿名報告として扱う）。
- 個人を特定する情報は使わない。使うのは匿名 uid と報告内容だけ。

区分と重み：
- owner（本人区分）：owner_uids.json に登録があり、かつ
  trust_config.json の owner_enabled が true のときだけ。重み 10.0。
  有効化は v1.1.0 公開時点の想定で、現時点は false（仕組みだけ先行）。
- trusted：score >= 0.75 かつ評価件数 >= 5 → 重み 3.0
- low：score <= 0.35 かつ評価件数 >= 5 → 重み 0.25（0にはしない。
  実測と食い違う報告にも局地的な雨などの正しい場合があるため）
- standard / unevaluated：重み 1.0

置き場所：重み表（user_trust.json）と設定（trust_config.json /
owner_uids.json）は公開リポジトリの外（~/workspace/sorairo-moyo/）に置く。
weather-repo の data/ は丸ごと公開されるため、uid を含むものは置かない。

使い方：
  python3 tools/report_trust.py [--config-dir ~/workspace/sorairo-moyo]
      [--actuals archive/actuals_archive.jsonl] [--out <path>] [--now ISO]
"""
import json, os, sys, glob
from datetime import datetime, timezone, timedelta
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JST = timezone(timedelta(hours=9))

RAIN_MM = 0.5               # 雨の有無の境目（verify_forecast.py と同じ）
HALF_LIFE_DAYS = 30.0       # 評価の半減期
PRIOR_AGREE = 3.0           # 平滑化の事前分布（一致側）
PRIOR_DISAGREE = 3.0        # 平滑化の事前分布（不一致側）
MIN_EVALUATED = 5.0         # 未評価とみなす上限（減衰後の評価件数）
TRUSTED_SCORE = 0.75
LOW_SCORE = 0.35
WEIGHT_OWNER = 10.0
WEIGHT_TRUSTED = 3.0
WEIGHT_STANDARD = 1.0
WEIGHT_LOW = 0.25
AMEDAS_EVENT_WEIGHT = 1.0
PEER_EVENT_WEIGHT = 0.5
PEER_MIN_OTHERS = 3         # 副軸が立つための「自分以外の報告」の最小件数
PEER_AGREE_RATIO = 0.75     # 副軸で多数側とみなす割合

DEFAULT_CONFIG_DIR = os.path.expanduser("~/workspace/sorairo-moyo")


def load_jsonl(path):
    rows = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
    return rows


def report_rain(rep):
    """報告の雨の有無を取り出す（形式の違いをここで吸収）。"""
    if isinstance(rep.get("raining"), bool):
        return rep["raining"]
    cond = rep.get("condition")
    if cond in ("rain", "no_rain"):
        return cond == "rain"
    if cond:
        return cond in ("RAIN", "RAIN_LIGHT", "RAIN_HEAVY", "THUNDER")
    return None


def hour_key(ts):
    return ts[:13] + ":00"


def parse_jst(ts):
    return datetime.strptime(ts[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=JST)


def evaluate_reports(reports, actuals, station_of, now):
    """uid ごとの評価を集める。

    actuals: {(station, hour_key): precip1h_mm}
    戻り値: {uid: {"agree": float, "disagree": float, "events": int,
                   "amedas_events": int, "peer_events": int}}
    """
    cells = defaultdict(list)
    for rep in reports:
        pid, ts = rep.get("point_id"), rep.get("reported_at") or ""
        rain = report_rain(rep)
        if pid and len(ts) >= 13 and rain is not None:
            cells[(pid, hour_key(ts))].append(rep)

    stats = {}
    seen_cell = set()  # (uid, point_id, hour) の評価は最初の1件だけ
    for rep in reports:
        uid = rep.get("uid") or ""
        pid, ts = rep.get("point_id"), rep.get("reported_at") or ""
        rain = report_rain(rep)
        if not uid or not pid or len(ts) < 13 or rain is None:
            continue
        hk = hour_key(ts)
        if (uid, pid, hk) in seen_cell:
            continue

        truth, weight, source = None, 0.0, None
        station = station_of.get(pid)
        precip = actuals.get((station, hk)) if station else None
        if precip is not None:
            truth, weight, source = precip >= RAIN_MM, AMEDAS_EVENT_WEIGHT, "amedas"
        else:
            others = [r for r in cells[(pid, hk)]
                      if (r.get("uid") or "") != uid]
            if len(others) >= PEER_MIN_OTHERS:
                frac = sum(1 for r in others if report_rain(r)) / len(others)
                if frac >= PEER_AGREE_RATIO:
                    truth = True
                elif frac <= 1 - PEER_AGREE_RATIO:
                    truth = False
                if truth is not None:
                    weight, source = PEER_EVENT_WEIGHT, "peer"
        if truth is None:
            continue

        seen_cell.add((uid, pid, hk))
        age_days = max(0.0, (now - parse_jst(ts)).total_seconds() / 86400.0)
        decay = 0.5 ** (age_days / HALF_LIFE_DAYS)
        s = stats.setdefault(uid, {"agree": 0.0, "disagree": 0.0, "events": 0,
                                   "amedas_events": 0, "peer_events": 0})
        if rain == truth:
            s["agree"] += weight * decay
        else:
            s["disagree"] += weight * decay
        s["events"] += 1
        s[source + "_events"] += 1
    return stats


def build_trust(reports, actuals, station_of, owner_uids, owner_enabled, now):
    """重み表を作る。戻り値は user_trust.json の中身。"""
    stats = evaluate_reports(reports, actuals, station_of, now)
    users = {}
    for uid, s in stats.items():
        evaluated = s["agree"] + s["disagree"]
        score = (s["agree"] + PRIOR_AGREE) / (evaluated + PRIOR_AGREE + PRIOR_DISAGREE)
        registered_owner = uid in owner_uids
        if owner_enabled and registered_owner:
            tier, weight = "owner", WEIGHT_OWNER
        elif evaluated < MIN_EVALUATED:
            tier, weight = "unevaluated", WEIGHT_STANDARD
        elif score >= TRUSTED_SCORE:
            tier, weight = "trusted", WEIGHT_TRUSTED
        elif score <= LOW_SCORE:
            tier, weight = "low", WEIGHT_LOW
        else:
            tier, weight = "standard", WEIGHT_STANDARD
        users[uid] = {
            "tier": tier, "weight": weight,
            "score": round(score, 4), "evaluated": round(evaluated, 3),
            "agree": round(s["agree"], 3), "disagree": round(s["disagree"], 3),
            "events": s["events"],
            "amedas_events": s["amedas_events"], "peer_events": s["peer_events"],
            "owner_registered": registered_owner,
        }
    # 実績がまだ無い登録済み本人も、区分の状態が分かるよう行だけは出す
    for uid in owner_uids:
        if uid not in users:
            users[uid] = {
                "tier": "owner" if owner_enabled else "unevaluated",
                "weight": WEIGHT_OWNER if owner_enabled else WEIGHT_STANDARD,
                "score": None, "evaluated": 0.0, "agree": 0.0, "disagree": 0.0,
                "events": 0, "amedas_events": 0, "peer_events": 0,
                "owner_registered": True,
            }
    summary = defaultdict(int)
    for u in users.values():
        summary[u["tier"]] += 1
    return {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M+09:00"),
        "owner_enabled": owner_enabled,
        "params": {
            "half_life_days": HALF_LIFE_DAYS, "min_evaluated": MIN_EVALUATED,
            "trusted_score": TRUSTED_SCORE, "low_score": LOW_SCORE,
            "weights": {"owner": WEIGHT_OWNER, "trusted": WEIGHT_TRUSTED,
                        "standard": WEIGHT_STANDARD, "low": WEIGHT_LOW},
        },
        "summary": dict(summary),
        "users": users,
    }


def main():
    args = sys.argv[1:]
    def opt(name, default=None):
        return args[args.index(name) + 1] if name in args else default

    config_dir = opt("--config-dir", DEFAULT_CONFIG_DIR)
    out_path = opt("--out", os.path.join(config_dir, "user_trust.json"))
    actuals_path = opt("--actuals", os.path.join(ROOT, "archive", "actuals_archive.jsonl"))
    now = (datetime.fromisoformat(opt("--now")) if "--now" in args
           else datetime.now(JST))

    reports = []
    report_dirs = [os.path.join(config_dir, "user_reports"),
                   os.path.join(ROOT, "data", "user_reports")]
    for d in report_dirs:
        for path in sorted(glob.glob(os.path.join(d, "*.jsonl"))):
            reports.extend(load_jsonl(path))

    actuals = {}
    for r in load_jsonl(actuals_path):
        if r.get("precip1h_mm") is not None:
            actuals[(r["station"], r["time"])] = r["precip1h_mm"]

    points = json.load(open(os.path.join(ROOT, "tools", "points.json"), encoding="utf-8"))
    plist = points if isinstance(points, list) else points.get("points", [])
    station_of = {p["id"]: p.get("amedas_station_code") for p in plist}

    config = {}
    cfg_path = os.path.join(config_dir, "trust_config.json")
    if os.path.exists(cfg_path):
        config = json.load(open(cfg_path, encoding="utf-8"))
    owner_enabled = bool(config.get("owner_enabled", False))
    owner_uids = set()
    own_path = os.path.join(config_dir, "owner_uids.json")
    if os.path.exists(own_path):
        owner_uids = set(json.load(open(own_path, encoding="utf-8")).get("uids", []))

    doc = build_trust(reports, actuals, station_of, owner_uids, owner_enabled, now)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    print(f"報告 {len(reports)} 件 / 実測 {len(actuals)} 件 → 重み表 {out_path}")
    print(f"本人区分: {'有効' if owner_enabled else '無効（仕組みだけ先行）'}"
          f" / 登録済み本人 uid {len(owner_uids)} 件")
    print("区分ごとの人数:", json.dumps(doc["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
