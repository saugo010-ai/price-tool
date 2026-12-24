"""商品棚の通知を、型番（ASIN）ごとに数える本体。

読む物（どれも読むだけ・書かない）:
  - 爆速通知の logs/hits*.csv（「リスト」が商品棚の行だけ使う）
  - 商品棚の控え logs/shelf_cache.json か、商品棚スプシ「メイン」の CSV

外の部品は使わない（Python の標準の部品だけ）。
"""

from __future__ import annotations

import csv
import glob
import json
import os
import re
import statistics
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))

# ---------------------------------------------------------------------------
# 設定（決まりの数字）。変える時はここか、設定ファイル（--config）で。
# ---------------------------------------------------------------------------

DEFAULTS = {
    # hits.csv の「リスト」の列にこの言葉が入っている行を、商品棚の通知として数える
    "list_name": "商品棚",
    # 最近として数える日数
    "days": 30,
    # 見込み利益の式（さばき場・爆速通知の商品棚の通知と同じ）:
    #   見込み利益 = 仕入目標 + max(想定売値 × margin_rate, 最低の粗利) − 出品の値段
    "margin_rate": 0.18,
    "min_gross": 2500,
    "min_gross_low": 2000,   # 想定売値が low_sell_line 以下の時の最低の粗利
    "low_sell_line": 10000,
    # 「利益が取れる」と数える線（見込み利益がこの額以上）
    "good_profit": 2000,
    # 優良（◎）の決まり: 最近の出品が good_listings 個以上・うち利益が取れる物が
    # good_ok 個以上・平均の見込み利益が good_profit 以上
    "good_listings": 3,
    "good_ok": 2,
    # 「別物が多いかも」の印を付ける線（題名に型番が見当たらない出品の割合）
    "mismatch_rate": 0.5,
    # 試験が足す作り物の行（数えない）
    "skip_url_words": ["m0000000001"],
    # ページの1商品に付ける「最近の出品」の数
    "recent_per_item": 5,
}

# hits.csv の見出しの呼び名。上にある物ほど先に当てる。
HIT_ALIASES = {
    "ts": ["日時", "時刻", "通知時刻", "通知日時", "検知時刻", "検知日時", "発見時刻",
           "timestamp", "datetime", "time", "ts", "found_at", "date"],
    "list": ["リスト", "リスト名", "list", "list_name"],
    "site": ["サイト", "売り場", "site", "source", "src"],
    "model": ["型番", "登録語", "検索キーワード", "キーワード", "model", "keyword", "kw"],
    "title": ["タイトル", "商品名", "題名", "出品名", "title", "name"],
    "target": ["仕入目標", "仕入れ目標", "仕入上限", "仕入れ上限", "目標価格", "目標",
               "target", "limit", "need"],
    "price": ["価格", "値段", "出品価格", "price"],
    "url": ["URL", "商品ページ", "リンク", "url", "link"],
    "asin": ["ASIN", "asin"],
    "profit": ["見込み利益", "見込利益", "利益", "profit"],
    "sell": ["想定売値", "売値", "sell"],
    "urgent": ["緊急", "urgent"],
    "auction": ["オークション", "auction"],
}

# 商品棚の控え（JSON・CSV）の項目の呼び名
SHELF_ALIASES = {
    "asin": ["asin", "ASIN"],
    "model": ["model", "型番", "kw", "keyword", "word", "検索KW", "検索kw", "key"],
    "need": ["need", "必要仕入れ値", "仕入目標", "target", "limit"],
    "sell": ["sell", "想定売値", "売値"],
    "rank": ["rank", "分析結果", "ランク"],
    "maker": ["maker", "メーカーorTransparency", "メーカー", "brand"],
    "name": ["name", "title", "商品名"],
}


# ---------------------------------------------------------------------------
# 小さな道具
# ---------------------------------------------------------------------------

def norm(s) -> str:
    """見出し・言葉を比べる形にそろえる（全角半角・大文字小文字・空白）。"""
    if s is None:
        return ""
    return unicodedata.normalize("NFKC", str(s)).strip().lower()


def model_key(s) -> str:
    """型番を比べる形に（全角半角・大文字・空白なし）。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(s or "")).upper())


def to_int(s):
    """「12,800円」「¥12800」「12800.0」→ 12800。読めなければ None。"""
    if s is None:
        return None
    if isinstance(s, bool):
        return None
    if isinstance(s, (int, float)):
        return int(round(s))
    t = unicodedata.normalize("NFKC", str(s)).strip()
    if not t:
        return None
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", t)
    if not m:
        return None
    try:
        return int(round(float(m.group(0).replace(",", ""))))
    except ValueError:
        return None


def truthy(s) -> bool:
    """「緊急」「オークション」の列。空・0・false・なし は いいえ。"""
    t = norm(s)
    return bool(t) and t not in ("0", "false", "no", "none", "-", "なし", "いいえ")


_TS_FORMATS = (
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M",
    "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d", "%Y/%m/%d",
)


def parse_ts(s):
    """時刻を、日本時間の（時間帯なしの）datetime に。読めなければ None。"""
    if s is None:
        return None
    t = unicodedata.normalize("NFKC", str(s)).strip()
    if not t:
        return None
    if re.fullmatch(r"\d{10}(\.\d+)?", t):          # 秒の数字
        return datetime.fromtimestamp(float(t), JST).replace(tzinfo=None)
    if re.fullmatch(r"\d{13}", t):                  # ミリ秒の数字
        return datetime.fromtimestamp(int(t) / 1000, JST).replace(tzinfo=None)
    try:
        d = datetime.fromisoformat(t.replace("Z", "+00:00"))
        if d.tzinfo is not None:
            d = d.astimezone(JST).replace(tzinfo=None)
        return d
    except ValueError:
        pass
    for f in _TS_FORMATS:
        try:
            return datetime.strptime(t, f)
        except ValueError:
            continue
    return None


def url_key(u) -> str:
    """同じ出品を1つに数えるための形（? と # の後ろを外す）。"""
    t = str(u or "").strip()
    t = re.split(r"[?#]", t, maxsplit=1)[0]
    return t.rstrip("/")


def site_of(site, url) -> str:
    s = norm(site)
    u = str(url or "").lower()
    if "mercari" in s or "メルカリ" in s or "mercari" in u:
        return "メルカリ"
    if "flea" in s or "ヤフフリ" in s or "フリマ" in s or "paypay" in s \
            or "paypayfleamarket" in u:
        return "ヤフフリ"
    if "auction" in s or "ヤフオク" in s or "auctions.yahoo" in u:
        return "ヤフオク"
    return str(site or "").strip() or "ほか"


# ---------------------------------------------------------------------------
# hits.csv を読む
# ---------------------------------------------------------------------------

def map_header(header, aliases=HIT_ALIASES, override=None):
    """見出しの行から「項目 → 何列目か」を作る。

    override は {"price": "値段の列の名前"} か {"price": 5}（0 から数えた列）。
    """
    cols = [norm(h) for h in header]
    out = {}
    used = set()
    override = override or {}
    for field, spec in override.items():
        if isinstance(spec, int):
            if 0 <= spec < len(cols):
                out[field] = spec
                used.add(spec)
        else:
            n = norm(spec)
            if n in cols:
                out[field] = cols.index(n)
                used.add(out[field])
    # 1回目: 名前がぴったり同じ
    for field, names in aliases.items():
        if field in out:
            continue
        for a in names:
            n = norm(a)
            hit = [i for i, c in enumerate(cols) if c == n and i not in used]
            if hit:
                out[field] = hit[0]
                used.add(hit[0])
                break
    # 2回目: 見出しが呼び名を含む（日本語の呼び名だけ・英語は取り違えやすい）
    for field, names in aliases.items():
        if field in out:
            continue
        for a in names:
            n = norm(a)
            if n.isascii() or len(n) < 2:
                continue
            hit = [i for i, c in enumerate(cols) if n in c and i not in used]
            if hit:
                out[field] = hit[0]
                used.add(hit[0])
                break
    return out


def looks_like_header(mapping) -> bool:
    return "list" in mapping or ("url" in mapping and "price" in mapping)


def _open_text(path):
    for enc in ("utf-8-sig", "cp932"):
        try:
            with open(path, encoding=enc, newline="") as f:
                f.read()
            return open(path, encoding=enc, newline="")
        except UnicodeDecodeError:
            continue
    return open(path, encoding="utf-8", errors="replace", newline="")


def read_hits_file(path, cfg, override=None):
    """1つの hits の CSV を読んで、商品棚の行だけを返す。

    返す物: (行のリスト, 読んだ様子)。行は dict（ts・model・title・price…）。
    """
    info = {"file": os.path.basename(path), "rows": 0, "shelf_rows": 0,
            "skipped": 0, "header": None, "mapping": {}, "problem": ""}
    rows = []
    want_list = norm(cfg["list_name"])
    with _open_text(path) as f:
        reader = csv.reader(f)
        try:
            header = next(reader)
        except StopIteration:
            info["problem"] = "空のファイル"
            return rows, info
        mapping = map_header(header, HIT_ALIASES, override)
        info["header"] = header
        info["mapping"] = {k: header[v] if v < len(header) else v
                           for k, v in mapping.items()}
        if not looks_like_header(mapping):
            info["problem"] = ("1行目が見出しに見えない（「リスト」の列が見つからない）。"
                               "--columns で列を教えてください")
            return rows, info
        need = [k for k in ("ts", "list", "price") if k not in mapping]
        if need:
            info["problem"] = "見つからない列: " + "・".join(need)
            if "list" not in mapping:
                return rows, info

        def cell(r, field):
            i = mapping.get(field)
            if i is None or i >= len(r):
                return ""
            return r[i]

        for r in reader:
            if not r:
                continue
            info["rows"] += 1
            if want_list not in norm(cell(r, "list")):
                continue
            url = cell(r, "url").strip()
            if any(w in url for w in cfg["skip_url_words"]):
                info["skipped"] += 1
                continue
            ts = parse_ts(cell(r, "ts"))
            if ts is None:
                info["skipped"] += 1
                continue
            rows.append({
                "ts": ts,
                "site": site_of(cell(r, "site"), url),
                "model": cell(r, "model").strip(),
                "title": cell(r, "title").strip(),
                "price": to_int(cell(r, "price")),
                "target": to_int(cell(r, "target")),
                "url": url,
                "asin": cell(r, "asin").strip().upper(),
                "profit": to_int(cell(r, "profit")),
                "sell": to_int(cell(r, "sell")),
                "urgent": truthy(cell(r, "urgent")),
                "auction": truthy(cell(r, "auction")),
            })
            info["shelf_rows"] += 1
    return rows, info


def read_hits(paths, cfg, override=None):
    """hits*.csv をまとめて読む。同じ行（時刻・出品・値段が同じ）は1つに。"""
    all_rows, infos, seen = [], [], set()
    for p in sorted(paths):
        rows, info = read_hits_file(p, cfg, override)
        infos.append(info)
        for r in rows:
            k = (r["ts"], r["url"] or r["title"], r["price"], r["model"])
            if k in seen:
                continue
            seen.add(k)
            all_rows.append(r)
    all_rows.sort(key=lambda r: r["ts"])
    return all_rows, infos


def find_hits_files(logs_dir):
    return sorted(glob.glob(os.path.join(logs_dir, "hits*.csv")))


# ---------------------------------------------------------------------------
# 商品棚の控えを読む（ASIN・想定売値・仕入目標・ランク）
# ---------------------------------------------------------------------------

def _pick(d, names):
    low = {norm(k): v for k, v in d.items()}
    for n in names:
        v = low.get(norm(n))
        if v not in (None, ""):
            return v
    return None


def _shelf_entry(d, key_hint=""):
    asin = str(_pick(d, SHELF_ALIASES["asin"]) or "").strip().upper()
    model = str(_pick(d, SHELF_ALIASES["model"]) or "").strip()
    hint = str(key_hint or "").strip()
    if not asin and re.fullmatch(r"[A-Z0-9]{10}", hint.upper()) and hint.upper().startswith("B0"):
        asin = hint.upper()
    if not model and hint and hint.upper() != asin:
        model = hint
    if not asin and not model:
        return None
    return {
        "asin": asin,
        "model": model,
        "need": to_int(_pick(d, SHELF_ALIASES["need"])),
        "sell": to_int(_pick(d, SHELF_ALIASES["sell"])),
        "rank": str(_pick(d, SHELF_ALIASES["rank"]) or "").strip(),
        "maker": str(_pick(d, SHELF_ALIASES["maker"]) or "").strip(),
        "name": str(_pick(d, SHELF_ALIASES["name"]) or "").strip(),
    }


def _walk_shelf(obj, out, key_hint="", depth=0):
    if depth > 4:
        return
    if isinstance(obj, list):
        for x in obj:
            _walk_shelf(x, out, "", depth + 1)
    elif isinstance(obj, dict):
        flat = {k: v for k, v in obj.items() if not isinstance(v, (dict, list))}
        looks = _pick(flat, SHELF_ALIASES["asin"]) or _pick(flat, SHELF_ALIASES["need"]) \
            or _pick(flat, SHELF_ALIASES["sell"])
        if looks:
            e = _shelf_entry(flat, key_hint)
            if e:
                out.append(e)
            return
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                _walk_shelf(v, out, k, depth + 1)


def read_shelf_json(path):
    """shelf_cache.json。形が少し違っても、ASIN・型番・need・sell を持つ行を拾う。"""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    out = []
    _walk_shelf(data, out)
    return out


def read_shelf_csv(path):
    """商品棚スプシ「メイン」を CSV にした物（見出しは1行目）。"""
    out = []
    with _open_text(path) as f:
        for d in csv.DictReader(f):
            e = _shelf_entry({k: v for k, v in d.items() if k})
            if e:
                out.append(e)
    return out


class Shelf:
    """商品棚の控えを、ASIN と型番で引けるようにした物。"""

    def __init__(self, entries=()):
        self.by_asin = {}
        self.by_model = defaultdict(list)
        for e in entries:
            if e["asin"]:
                self.by_asin.setdefault(e["asin"], e)
            for word in re.split(r"[\n,、/|]+", e["model"] or ""):
                k = model_key(word)
                if k and e not in self.by_model[k]:
                    self.by_model[k].append(e)

    def __len__(self):
        return len(self.by_asin) or sum(len(v) for v in self.by_model.values())

    def find(self, asin, model):
        """(控えの行 か None, 同じ型番の ASIN の候補)。

        型番がちょうど1行の時だけ結ぶ（さばき場と同じ決まり）。
        """
        if asin and asin in self.by_asin:
            return self.by_asin[asin], [asin]
        cands = self.by_model.get(model_key(model), [])
        asins = [c["asin"] for c in cands if c["asin"]]
        if len(cands) == 1:
            return cands[0], asins
        return None, asins


# ---------------------------------------------------------------------------
# 数える
# ---------------------------------------------------------------------------

def est_profit(price, need, sell, cfg):
    """見込み利益 = 仕入目標 + max(想定売値×18%, 最低の粗利) − 出品の値段。"""
    if price is None or need is None or sell is None:
        return None
    floor = cfg["min_gross_low"] if sell <= cfg["low_sell_line"] else cfg["min_gross"]
    return int(round(need + max(sell * cfg["margin_rate"], floor) - price))


def _has_model(title, model) -> bool:
    k = model_key(model)
    if not k:
        return True
    t = model_key(title)
    if k in t:
        return True
    # ハイフンの有り無しの違いは同じと見る
    return k.replace("-", "") in t.replace("-", "")


def _stats(listings, cfg):
    """出品の集まり → 数字。オークションは値段・利益の計算から外す。"""
    buy = [x for x in listings if not x["auction"]]
    prices = [x["price"] for x in buy if x["price"] is not None]
    profits = [x["profit"] for x in buy if x["profit"] is not None]
    gaps = [x["gap"] for x in buy if x["gap"] is not None]
    ok = [p for p in profits if p >= cfg["good_profit"]]
    return {
        "rings": sum(x["rings"] for x in listings),
        "listings": len(listings),
        "auctions": len(listings) - len(buy),
        "avg_price": int(round(statistics.mean(prices))) if prices else None,
        "min_price": min(prices) if prices else None,
        "avg_profit": int(round(statistics.mean(profits))) if profits else None,
        "med_profit": int(round(statistics.median(profits))) if profits else None,
        "max_profit": max(profits) if profits else None,
        "profit_n": len(profits),
        "ok": len(ok),
        "profit_sum": sum(p for p in profits if p > 0),
        "avg_gap": int(round(statistics.mean(gaps))) if gaps else None,
    }


def _tier(s30, mismatch, cfg):
    """優良候補の印。◎ 優良／○ 候補／△ 利益が分からない／－ 最近は鳴っていない・薄い。"""
    if s30["listings"] == 0:
        return "－"
    if s30["profit_n"] == 0:
        return "△"
    if (s30["listings"] >= cfg["good_listings"] and s30["ok"] >= cfg["good_ok"]
            and (s30["avg_profit"] or 0) >= cfg["good_profit"]
            and mismatch < cfg["mismatch_rate"]):
        return "◎"
    if s30["ok"] >= 1:
        return "○"
    return "－"


def aggregate(rows, shelf=None, cfg=None, now=None):
    """商品棚の通知の行 → ページ・CSV に出す形（dict）。"""
    cfg = dict(DEFAULTS, **(cfg or {}))
    shelf = shelf or Shelf()
    now = now or datetime.now(JST).replace(tzinfo=None)
    since = now - timedelta(days=cfg["days"])

    groups = {}
    for r in rows:
        entry, cand = shelf.find(r["asin"], r["model"])
        asin = r["asin"] or (entry["asin"] if entry else "")
        key = asin or ("kw:" + model_key(r["model"]))
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"key": key, "asin": asin, "cand": [], "entry": entry,
                               "models": Counter(), "listings": {}, "urgent": 0}
        if not g["entry"] and entry:
            g["entry"] = entry
        for a in cand:
            if a not in g["cand"]:
                g["cand"].append(a)
        if r["model"]:
            g["models"][r["model"]] += 1
        if r["urgent"]:
            g["urgent"] += 1

        need = r["target"] if r["target"] is not None else (entry["need"] if entry else None)
        sell = r["sell"] if r["sell"] is not None else (entry["sell"] if entry else None)
        profit = r["profit"] if r["profit"] is not None else est_profit(r["price"], need, sell, cfg)
        gap = (need - r["price"]) if (need is not None and r["price"] is not None) else None

        lk = url_key(r["url"]) or "row:%s:%s" % (r["ts"].isoformat(), r["title"])
        x = g["listings"].get(lk)
        if x is None:
            x = g["listings"][lk] = {"url": r["url"], "first": r["ts"], "rings": 0,
                                     "first_price": r["price"]}
        # 同じ出品が値下げでまた鳴った時は、新しい値段で上書き（行は時刻の順に来る）
        x.update({"last": r["ts"], "title": r["title"] or x.get("title", ""),
                  "site": r["site"], "price": r["price"], "target": need, "sell": sell,
                  "profit": profit, "gap": gap, "auction": r["auction"],
                  "model_ok": _has_model(r["title"], r["model"])})
        x["rings"] += 1

    first_all = rows[0]["ts"] if rows else None
    span_days = max(1.0, (now - first_all).total_seconds() / 86400) if first_all else 1.0

    items = []
    for g in groups.values():
        ls = sorted(g["listings"].values(), key=lambda x: x["last"], reverse=True)
        recent = [x for x in ls if x["last"] >= since]
        s30, sall = _stats(recent, cfg), _stats(ls, cfg)
        entry = g["entry"] or {}
        mismatch = (sum(1 for x in ls if not x["model_ok"]) / len(ls)) if ls else 0.0
        sites = Counter(x["site"] for x in ls)
        model = g["models"].most_common(1)[0][0] if g["models"] else (entry.get("model") or "")
        items.append({
            "key": g["key"],
            "asin": g["asin"],
            "cand": g["cand"] if not g["asin"] else [],
            "model": model,
            "maker": entry.get("maker", ""),
            "name": entry.get("name", ""),
            "rank": entry.get("rank", ""),
            "need": entry.get("need"),
            "sell": entry.get("sell"),
            "tier": _tier(s30, mismatch, cfg),
            "d30": s30,
            "all": sall,
            # 月に何個出るか（記録の始めからの平均）
            "per_month": round(sall["listings"] / span_days * 30, 1),
            "first": min(x["first"] for x in ls).strftime("%Y-%m-%d %H:%M"),
            "last": ls[0]["last"].strftime("%Y-%m-%d %H:%M"),
            "sites": dict(sites),
            "urgent": g["urgent"],
            "mismatch": round(mismatch, 2),
            "recent": [{
                "ts": x["last"].strftime("%m/%d %H:%M"),
                "site": x["site"], "title": x["title"], "price": x["price"],
                "profit": x["profit"], "url": x["url"], "rings": x["rings"],
                "auction": x["auction"], "model_ok": x["model_ok"],
            } for x in ls[:cfg["recent_per_item"]]],
        })

    tier_order = {"◎": 0, "○": 1, "△": 2, "－": 3}
    items.sort(key=lambda i: (tier_order[i["tier"]], -i["d30"]["profit_sum"],
                              -i["d30"]["listings"], -i["all"]["listings"], i["model"]))
    for n, i in enumerate(items, 1):
        i["no"] = n

    recent_rows = [r for r in rows if r["ts"] >= since]
    return {
        "meta": {
            "made_at": now.strftime("%Y-%m-%d %H:%M"),
            "days": cfg["days"],
            "first_hit": first_all.strftime("%Y-%m-%d %H:%M") if first_all else "",
            "last_hit": rows[-1]["ts"].strftime("%Y-%m-%d %H:%M") if rows else "",
            "span_days": round(span_days, 1),
            "rings_all": len(rows),
            "rings_30": len(recent_rows),
            "items": len(items),
            "items_30": sum(1 for i in items if i["d30"]["listings"]),
            "good": sum(1 for i in items if i["tier"] == "◎"),
            "maybe": sum(1 for i in items if i["tier"] == "○"),
            "unknown": sum(1 for i in items if i["tier"] == "△"),
            "shelf_rows": len(shelf),
            "rule": {k: cfg[k] for k in ("margin_rate", "min_gross", "min_gross_low",
                                         "low_sell_line", "good_profit", "good_listings",
                                         "good_ok", "mismatch_rate")},
        },
        "items": items,
    }


# ---------------------------------------------------------------------------
# CSV（スプシに貼れる形）
# ---------------------------------------------------------------------------

CSV_HEAD = ["順位", "印", "型番", "ASIN", "メーカー", "ランク",
            "通知回数(30日)", "出品の数(30日)", "利益が取れる出品(30日)",
            "平均の見込み利益(30日)", "見込み利益の合計(30日)",
            "通知回数(累計)", "出品の数(累計)", "月あたりの出品", "平均の見込み利益(累計)",
            "平均の出品の値段(累計)", "一番安い値段(累計)", "仕入目標", "想定売値",
            "最後に鳴った日", "メルカリ", "ヤフフリ", "題名に型番なしの割合", "Amazon", "Keepa"]


def csv_rows(result):
    yield CSV_HEAD
    for i in result["items"]:
        a = i["asin"]
        yield [i["no"], i["tier"], i["model"], a or "／".join(i["cand"]), i["maker"], i["rank"],
               i["d30"]["rings"], i["d30"]["listings"], i["d30"]["ok"],
               _blank(i["d30"]["avg_profit"]), i["d30"]["profit_sum"],
               i["all"]["rings"], i["all"]["listings"], i["per_month"],
               _blank(i["all"]["avg_profit"]), _blank(i["all"]["avg_price"]),
               _blank(i["all"]["min_price"]), _blank(i["need"]), _blank(i["sell"]),
               i["last"], i["sites"].get("メルカリ", 0), i["sites"].get("ヤフフリ", 0),
               i["mismatch"],
               "https://www.amazon.co.jp/dp/" + a if a else "",
               "https://keepa.com/#!product/5-" + a if a else ""]


def _blank(v):
    return "" if v is None else v


def write_csv(result, path):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(csv_rows(result))
