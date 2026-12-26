#!/usr/bin/env python3
"""空色もよう「いまの空を報告」の Firestore → jsonl 書き出し（2026-12-26 新設）。

信頼度パイプライン（report_trust.py）と精度検証（verify_forecast.py）の材料を作る。

- 読み取りは Firestore REST のみ（匿名認証でサインインして一覧取得）。
  Spark 無料枠の範囲で動き、追加の鍵やサービスアカウントは使わない。
- 出力先の既定は ~/workspace/sorairo-moyo/user_reports/（公開リポジトリの外）。
  理由：weather-repo の data/ は generate.yml が `git add data` で丸ごと
  公開してしまうため、uid を含む行を data/ には置かない。
- 毎回、全件を取り直して書き換える（訂正・取り消しが反映される形）。
  同じ doc_id は1行だけ。
- 時刻は JST 表記（"2026-12-25T22:25"）にそろえる。アーカイブ側の
  時刻キー（JST の "YYYY-MM-DDTHH:00"）と突き合わせられる形。
- verify_forecast.py の既存の読み取り形式に合わせ、condition は
  "rain" / "no_rain"（raining から導出）に正規化し、元のパターンは
  sky_condition に残す。

使い方:
  python3 tools/export_reports.py [--out <path>]
"""
import json, os, sys, urllib.request
from datetime import datetime, timezone, timedelta

JST = timezone(timedelta(hours=9))
PROJECT_ID = "sorairo-moyo"
DEFAULT_OUT = os.path.expanduser("~/workspace/sorairo-moyo/user_reports/firestore_reports.jsonl")
GOOGLE_SERVICES = os.path.expanduser("~/workspace/sorairo-moyo/google-services.json")


def api_key():
    k = os.environ.get("SORAIRA_API_KEY")
    if k:
        return k
    doc = json.load(open(GOOGLE_SERVICES, encoding="utf-8"))
    for c in doc.get("client", []):
        pkg = c.get("client_info", {}).get("android_client_info", {}).get("package_name")
        keys = c.get("api_key") or []
        if pkg == "jp.studiotaiju.tenkidori" and keys:
            return keys[0]["current_key"]
    raise SystemExit("APIキーが見つかりません（SORAIRA_API_KEY で指定も可）")


def post_json(url, payload, headers=None):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def get_json(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def field(fields, name):
    v = (fields or {}).get(name) or {}
    for kind in ("stringValue", "booleanValue", "timestampValue", "integerValue"):
        if kind in v:
            return v[kind]
    return None


def fetch_rows(key):
    """Firestore の /reports を全件取得し、正規化した行のリストを返す。

    main() の書き出しと、report_summary.py の集計で同じ取得を使うための
    切り出し（2026-12-26、v1.2.0 の読み出し経路で追加）。
    """
    tok = post_json(
        f"https://identitytoolkit.googleapis.com/v1/accounts:signUp?key={key}",
        {"returnSecureToken": True})["idToken"]
    headers = {"Authorization": f"Bearer {tok}"}

    docs, page_token = [], None
    base = (f"https://firestore.googleapis.com/v1/projects/{PROJECT_ID}"
            f"/databases/(default)/documents/reports?pageSize=300")
    while True:
        url = base + (f"&pageToken={page_token}" if page_token else "")
        body = get_json(url, headers)
        docs.extend(body.get("documents", []))
        page_token = body.get("nextPageToken")
        if not page_token:
            break

    rows = []
    for d in docs:
        f = d.get("fields", {})
        ts_utc = field(f, "reported_at")
        if not ts_utc:
            continue
        dt = datetime.fromisoformat(ts_utc.replace("Z", "+00:00")).astimezone(JST)
        raining = bool(field(f, "raining"))
        rows.append({
            "doc_id": d["name"].split("/")[-1],
            "point_id": field(f, "point_id"),
            "point_name": field(f, "point_name"),
            "prefecture": field(f, "prefecture"),
            "condition": "rain" if raining else "no_rain",
            "sky_condition": field(f, "condition"),
            "raining": raining,
            "uid": field(f, "uid") or "",
            "reported_at": dt.strftime("%Y-%m-%dT%H:%M"),
            "reported_at_utc": ts_utc,
            "app_version": field(f, "app_version"),
        })
    rows.sort(key=lambda r: r["reported_at"])
    return rows


def main():
    args = sys.argv[1:]
    out_path = args[args.index("--out") + 1] if "--out" in args else DEFAULT_OUT
    key = api_key()
    rows = fetch_rows(key)

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    with_uid = sum(1 for r in rows if r["uid"])
    print(f"書き出し: {len(rows)} 件（uid あり {with_uid} 件）→ {out_path}")


if __name__ == "__main__":
    main()
