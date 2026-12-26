#!/usr/bin/env python3
"""空色もよう「いまの空」の実況サマリ配信（2026-12-26、v1.2.0 で新設）。

役割：利用者報告を信頼度の重みつきで集計し、地点ごとの「現在の実況
サマリ」を天気データと一緒に配信する（data/report_summary.json）。
アプリの「いまの空（みんなの実況）」表示と、雨の通知の文面補助が
このファイルだけを読む（実況で直す_検討.md の案B：判定の正本は
ここ1か所に保つ）。

設計（検討資料2節の発動条件どおり）：
- 対象は直近30分以内の報告だけ。報告者ごとに最新の1件だけを数える
  （同じ人の連投で重みを稼げないようにする）。
- 立つ条件は全部そろったときだけ：重みの合計 3.0 以上／報告者 2者以上／
  雨側の重み比率が 2/3 以上（雨）または 1/3 以下（乾き）。
  割れている地点はサマリを出さない。
- 本人区分（owner）の報告だけでは立てない（報告者2者以上の条件は
  本人にも適用する。精度検証側の「絶対的に重視」とは扱いを分ける）。
- サマリには集計結果だけを入れ、uid やドキュメントIDは一切含めない
  （data/ は公開されるため）。

実行の形：
- update-current ワークフロー（10分ごと）から呼ばれる。補助データの
  生成が現在値の更新を止めないよう、このスクリプトは失敗しても
  終了コード 0 で終わり、理由を標準出力に残す。依存モジュールの
  import の失敗も同じ扱いで、try の外では落とさない。
- Firestore の API キーは環境変数 SORAIRA_API_KEY（Actions では
  Secrets から渡す）。地元では export_reports.api_key() が
  google-services.json から読む。キーが無い環境では
  「skipped_no_key」として何もせず終わる（generate.py の
  OpenWeather と同じ扱い）。
- 信頼度の重みは report_trust.build_trust で毎回計算する
  （重み表ファイルを経由しないので、判定が検証側とずれない）。
  本人区分の設定は地元では ~/workspace/sorairo-moyo/ の設定ファイル、
  Actions では環境変数 SORAIRA_OWNER_ENABLED=1 と
  SORAIRA_OWNER_UIDS（JSON配列）から読む。どちらも無ければ無効
  （現行の実態どおり）。

使い方：
  python3 tools/report_summary.py [--out data/report_summary.json]
      [--now ISO] [--reports <jsonl>]（--reports は検証用：Firestore を
      読まずにそのファイルの報告で集計する）
"""
import json, os, sys
from datetime import datetime, timezone, timedelta
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import export_reports
    import report_trust
    from report_trust import report_rain
    _IMPORT_ERROR = None
except Exception as e:  # 依存モジュール側の破損でも、このスクリプトの
    # import で落ちて現在値の更新を止めないよう、失敗はここで受け止め、
    # main() が理由を残して終了コード 0 で終わる（2026-12-26 の
    # export_reports.py Base64 化事故の再発防止）。
    _IMPORT_ERROR = e

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JST = timezone(timedelta(hours=9))

WINDOW_MS = 30 * 60 * 1000      # 実況として扱う新しさ（検討資料：30分）
MIN_WEIGHT_SUM = 3.0            # 重みの合計の下限（verify_forecast と同じ）
MIN_REPORTERS = 2               # 報告者の数の下限（本人にも適用）
RAIN_RATIO_HI = 2.0 / 3.0       # 雨側と立つ比率
RAIN_RATIO_LO = 1.0 / 3.0       # 乾き側と立つ比率
CLOCK_SKEW_MS = 5 * 60 * 1000   # 未来側のゆるみ（端末時計のずれ対策）

DEFAULT_CONFIG_DIR = os.path.expanduser("~/workspace/sorairo-moyo")


def parse_jst_ms(ts):
    """export 形式の reported_at（"YYYY-MM-DDTHH:MM"、JST）→ エポックms。"""
    dt = datetime.strptime(ts[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=JST)
    return int(dt.timestamp() * 1000)


def summarize(reports, trust_doc, now_ms):
    """地点ごとの実況サマリを作る。戻り値は points の辞書。

    reports: export_reports.fetch_rows 形式の行。
    trust_doc: report_trust.build_trust の戻り値（users に uid ごとの
    weight と tier が入っている）。
    """
    users = (trust_doc or {}).get("users", {})

    def weight_of(uid):
        return users.get(uid, {}).get("weight", 1.0)

    def tier_of(uid):
        return users.get(uid, {}).get("tier", "unevaluated")

    # 地点 × 報告者ごとに、窓の中の最新の報告だけを残す
    latest = {}
    for rep in reports:
        pid = rep.get("point_id")
        ts = rep.get("reported_at") or ""
        rain = report_rain(rep)
        if not pid or len(ts) < 16 or rain is None:
            continue
        try:
            at_ms = parse_jst_ms(ts)
        except ValueError:
            continue
        if at_ms < now_ms - WINDOW_MS or at_ms > now_ms + CLOCK_SKEW_MS:
            continue
        identity = rep.get("uid") or rep.get("doc_id") or ""
        if not identity:
            continue
        key = (pid, identity)
        if key not in latest or at_ms > latest[key]["at_ms"]:
            cond = rep.get("sky_condition")
            if cond not in ("SUNNY", "CLOUDY_THIN", "CLOUDY",
                            "RAIN_LIGHT", "RAIN", "RAIN_HEAVY",
                            "SLEET", "SNOW_LIGHT", "SNOW_FLUFFY", "SNOW",
                            "SNOW_HEAVY", "THUNDER", "FOG"):
                cond = "RAIN" if rain else "CLOUDY"
            latest[key] = {
                "uid": rep.get("uid") or "",
                "rain": rain,
                "condition": cond,
                "at_ms": at_ms,
            }

    cells = defaultdict(list)
    for (pid, _identity), row in latest.items():
        cells[pid].append(row)

    points = {}
    for pid, rows in cells.items():
        if len(rows) < MIN_REPORTERS:
            continue
        total_w = sum(weight_of(r["uid"]) for r in rows)
        if total_w < MIN_WEIGHT_SUM:
            continue
        rain_w = sum(weight_of(r["uid"]) for r in rows if r["rain"])
        ratio = rain_w / total_w
        if ratio >= RAIN_RATIO_HI:
            side = "rain"
        elif ratio <= RAIN_RATIO_LO:
            side = "dry"
        else:
            continue  # 割れている地点は出さない
        cond_w = defaultdict(float)
        for r in rows:
            cond_w[r["condition"]] += weight_of(r["uid"])
        top_condition = max(cond_w.items(), key=lambda kv: kv[1])[0]
        points[pid] = {
            "side": side,
            "top_condition": top_condition,
            "reporter_count": len(rows),
            "latest_report_at_epoch_ms": max(r["at_ms"] for r in rows),
            "includes_trusted": any(
                tier_of(r["uid"]) in ("trusted", "owner") for r in rows),
        }
    return points


def build_document(reports, trust_doc, now):
    now_ms = int(now.timestamp() * 1000)
    return {
        "format_version": 1,
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%S+09:00"),
        "generated_at_epoch_ms": now_ms,
        "points": summarize(reports, trust_doc, now_ms),
    }


def load_owner_config():
    """本人区分の設定（地元の設定ファイル → 環境変数の順）。"""
    enabled, uids = False, set()
    cfg_path = os.path.join(DEFAULT_CONFIG_DIR, "trust_config.json")
    if os.path.exists(cfg_path):
        try:
            enabled = bool(json.load(open(cfg_path, encoding="utf-8"))
                           .get("owner_enabled", False))
        except (ValueError, OSError):
            pass
    own_path = os.path.join(DEFAULT_CONFIG_DIR, "owner_uids.json")
    if os.path.exists(own_path):
        try:
            uids = set(json.load(open(own_path, encoding="utf-8"))
                       .get("uids", []))
        except (ValueError, OSError):
            pass
    if os.environ.get("SORAIRA_OWNER_ENABLED") in ("1", "true"):
        enabled = True
    env_uids = os.environ.get("SORAIRA_OWNER_UIDS")
    if env_uids:
        try:
            uids = set(json.loads(env_uids))
        except ValueError:
            pass
    return enabled, uids


def load_actuals():
    path = os.path.join(ROOT, "archive", "actuals_archive.jsonl")
    actuals = {}
    for r in report_trust.load_jsonl(path):
        if r.get("precip1h_mm") is not None:
            actuals[(r["station"], r["time"])] = r["precip1h_mm"]
    return actuals


def load_station_of():
    points = json.load(open(os.path.join(ROOT, "tools", "points.json"),
                            encoding="utf-8"))
    plist = points if isinstance(points, list) else points.get("points", [])
    return {p["id"]: p.get("amedas_station_code") for p in plist}


def api_key_available():
    if os.environ.get("SORAIRA_API_KEY"):
        return True
    return os.path.exists(export_reports.GOOGLE_SERVICES)


def main():
    if _IMPORT_ERROR is not None:
        print(f"report_summary: failed (import: "
              f"{type(_IMPORT_ERROR).__name__}: {_IMPORT_ERROR})")
        return 0

    args = sys.argv[1:]

    def opt(name, default=None):
        return args[args.index(name) + 1] if name in args else default

    out_path = opt("--out", os.path.join(ROOT, "data", "report_summary.json"))
    now = (datetime.fromisoformat(opt("--now")) if "--now" in args
           else datetime.now(JST))

    try:
        reports_path = opt("--reports")
        if reports_path:
            reports = report_trust.load_jsonl(reports_path)
        else:
            if not api_key_available():
                print("report_summary: skipped_no_key"
                      "（SORAIRA_API_KEY が無く google-services.json も無い）")
                return 0
            reports = export_reports.fetch_rows(export_reports.api_key())

        owner_enabled, owner_uids = load_owner_config()
        trust_doc = report_trust.build_trust(
            reports, load_actuals(), load_station_of(),
            owner_uids, owner_enabled, now)
        doc = build_document(reports, trust_doc, now)
    except Exception as e:  # 補助データの失敗で現在値の更新を止めない
        print(f"report_summary: failed ({type(e).__name__}: {e})")
        return 0

    try:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
    except Exception as e:  # 書き出しの失敗でも現在値の更新を止めない
        print(f"report_summary: failed (write: {type(e).__name__}: {e})")
        return 0
    print(f"report_summary: 報告 {len(reports)} 件 → サマリ {len(doc['points'])} 地点"
          f" → {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
