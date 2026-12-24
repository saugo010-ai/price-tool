"""商品棚の通知を、型番（ASIN）ごとに数える本体。

読む物（どれも読むだけ・書かない）:
  - 爆速通知の logs/hits*.csv（「リスト」が商品棚の行だけ使う）
  - 商品棚の控え logs/shelf_cache.json か、商品棚スプシ「メイン」の CSV

外の部品は使わない（Python の標準の部品だけ・3.8 でも動く書き方）。
"""

from __future__ import annotations

import csv
import glob
import json
import math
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
    # hits.csv の「リスト」の列がこの名前の行を、商品棚の通知として数える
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
    # 優良（◎）の決まり: 最近の（利益を出せた）出品が good_listings 個以上・うち利益が
    # 取れる物が good_ok 個以上・見込み利益の真ん中が good_profit 以上
    "good_listings": 3,
    "good_ok": 2,
    # 「別物が多いかも」の印を付ける線（題名に型番が見当たらない出品の割合）
    "mismatch_rate": 0.5,
    # 値段が仕入目標のこの割合より安い出品は「安すぎ＝部品や箱だけかも」として
    # 値段・利益の計算から外す
    "cheap_ratio": 0.35,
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
    "model": ["型番", "登録語", "検索キーワード", "検索KW", "キーワード", "ヒット語", "ワード",
              "model", "keyword", "kw"],
    "title": ["タイトル", "商品名", "題名", "出品名", "title", "name"],
    "target": ["仕入目標", "仕入れ目標", "仕入上限", "仕入れ上限", "目標価格", "目標",
               "target", "need"],
    "price": ["価格", "値段", "出品価格", "price"],
    "url": ["URL", "商品URL", "出品URL", "商品ページ", "リンク", "url", "link"],
    "asin": ["ASIN", "asin"],
    "profit": ["見込み利益", "見込利益", "利益", "profit"],
    "sell": ["想定売値", "売値", "sell"],
    "urgent": ["緊急", "urgent"],
    "auction": ["オークション", "auction"],
}
# 「含む」で当てる時に、この字が入った見出しは取らない（取り違えの元）
HIT_EXCLUDE = {
    "ts": ["出品", "更新", "売"],
    "model": ["ng", "除外", "必須"],
    "title": ["amazon", "アマゾン"],
    "target": ["利益", "率", "差"],
    "price": ["元", "前", "旧", "開始", "目標", "売", "相場", "amazon", "アマゾン", "新品", "参考",
              "最低", "最高", "平均", "差", "定価"],
    "profit": ["率", "目標", "最低", "粗"],
    "sell": ["日", "数"],
    "url": ["画像", "写真", "検索", "image", "img", "thumb", "サムネ", "出品者", "amazon",
            "アマゾン", "keepa"],
}
# これが無いと数えられない列
REQUIRED = ("ts", "list", "model", "url", "price")

# 商品棚の控え（JSON・CSV）の項目の呼び名
SHELF_ALIASES = {
    "asin": ["asin", "ASIN"],
    "model": ["model", "型番", "kw", "kws", "keyword", "keywords", "word", "words",
              "検索KW", "検索kw", "key"],
    "need": ["need", "必要仕入れ値", "仕入目標", "target"],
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


_INT_RE = re.compile(r"^[¥\\]?\s*(-?\d[\d,]*)(?:\.0+)?\s*円?$")


def to_int(s):
    """「12,800円」「¥12800」「12800.0」→ 12800。お金の形でなければ None。

    わざと厳しくしてある（「1.2万」「12.800」「WH-1000XM4」は None）。
    ゆるく読むと、列を取り違えた時に、まちがった数字が黙って出るため。
    """
    if s is None or isinstance(s, bool):
        return None
    if isinstance(s, (int, float)):
        if isinstance(s, float) and not math.isfinite(s):
            return None
        return int(round(s))
    t = unicodedata.normalize("NFKC", str(s)).strip()
    m = _INT_RE.match(t)
    if not m:
        return None
    return int(m.group(1).replace(",", ""))


_FALSY = {"", "0", "false", "no", "none", "-", "なし", "いいえ", "×", "n", "off", "通常", "null"}


def truthy(s) -> bool:
    """「緊急」「オークション」の列。数字は 0 より大きい時だけ はい。"""
    t = norm(s)
    if t in _FALSY:
        return False
    v = to_int(t)
    if v is not None:
        return v > 0
    try:
        return float(t) > 0
    except ValueError:
        return True


_TS_RE = re.compile(
    r"^(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})日?"
    r"(?:[T\s]*(\d{1,2}):(\d{2})(?::(\d{2})(?:[.,](\d{1,6}))?)?)?"
    r"\s*(Z|[+-]\d{2}:?\d{2})?$", re.I)


def parse_ts(s):
    """時刻を、日本時間の（時間帯なしの）datetime に。読めなければ None。

    Python の版で読める形が変わらないよう、自分で読む。
    """
    if s is None:
        return None
    t = unicodedata.normalize("NFKC", str(s)).strip()
    if not t:
        return None
    try:
        if re.fullmatch(r"\d{10}(\.\d+)?", t):          # 秒の数字
            return datetime.fromtimestamp(float(t), JST).replace(tzinfo=None)
        if re.fullmatch(r"\d{13}", t):                  # ミリ秒の数字
            return datetime.fromtimestamp(int(t) / 1000, JST).replace(tzinfo=None)
    except (ValueError, OverflowError, OSError):
        return None
    t = re.sub(r"\((?:月|火|水|木|金|土|日)(?:曜日?)?\)", " ", t)
    t = re.sub(r"\s*JST$", "", t, flags=re.I).strip()
    m = _TS_RE.match(t)
    if not m:
        return None
    y, mo, d, h, mi, sec, frac, tz = m.groups()
    try:
        out = datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(sec or 0),
                       int((frac or "0").ljust(6, "0")))
    except ValueError:
        return None
    if tz:
        if tz.upper() == "Z":
            off = timedelta(0)
        else:
            sign = -1 if tz[0] == "-" else 1
            digits = tz[1:].replace(":", "")
            off = sign * timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
        out = out - off + timedelta(hours=9)
    return out


_KNOWN_ITEM_HOSTS = ("mercari.com", "paypayfleamarket.yahoo.co.jp")


def url_key(u) -> str:
    """同じ出品を1つに数えるための形。

    # の後ろは外す。? の後ろは、メルカリ・ヤフフリ（番号が道の中にある）だけ外す。
    """
    t = str(u or "").strip()
    t = t.split("#", 1)[0]
    if any(h in t.lower() for h in _KNOWN_ITEM_HOSTS):
        t = t.split("?", 1)[0]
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

def map_header(header, aliases=HIT_ALIASES, override=None, fuzzy=None):
    """見出しの行から「項目 → 何列目か」を作る。

    fuzzy にリストを渡すと、名前がぴったりでなく「含む」で当てた項目の名前を入れる
    （取り違えているかもしれないので、使う側が知らせに出す）。

    override は {"price": "値段の列の名前"} か {"price": 5}（0 から数えた列）。
    番号は見出しより後ろでもよい（後から足された列を指せる）。
    名前が見出しに無い時は ValueError。
    """
    cols = [norm(h) for h in header]
    out = {}
    used = set()
    for field, spec in (override or {}).items():
        if field not in aliases:
            raise ValueError("--columns の項目「%s」は知らない名前です（使える名前: %s）"
                             % (field, "・".join(aliases)))
        if isinstance(spec, bool) or not isinstance(spec, (int, str)):
            raise ValueError("--columns の「%s」は、列の名前か 0 から数えた番号で" % field)
        if isinstance(spec, int):
            if spec < 0:
                raise ValueError("--columns の「%s」の番号が 0 より小さい" % field)
            out[field] = spec
        else:
            n = norm(spec)
            if n not in cols:
                raise ValueError("--columns の「%s」＝「%s」が見出しにありません" % (field, spec))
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
    # 2回目: 見出しが呼び名を含む（日本語の呼び名と url だけ・英語は取り違えやすい）
    for field, names in aliases.items():
        if field in out:
            continue
        bad = [norm(x) for x in HIT_EXCLUDE.get(field, [])]
        for a in names:
            n = norm(a)
            if (n.isascii() and n != "url") or len(n) < 2:
                continue
            hit = [i for i, c in enumerate(cols)
                   if n in c and i not in used and not any(b in c for b in bad)]
            if hit:
                out[field] = hit[0]
                used.add(hit[0])
                if fuzzy is not None:
                    fuzzy.append(field)
                break
    return out


def check_override(override):
    """--columns の中身の形を確かめる（まちがいは ValueError）。見出しとは比べない。"""
    if override is None:
        return
    if not isinstance(override, dict):
        raise ValueError("--columns は {\"項目\": \"列の名前か番号\"} の形で")
    map_header([], HIT_ALIASES, {k: v for k, v in override.items() if not isinstance(v, str)})
    for k in override:
        if k not in HIT_ALIASES:
            raise ValueError("--columns の項目「%s」は知らない名前です（使える名前: %s）"
                             % (k, "・".join(HIT_ALIASES)))


_LIST_NAMES = frozenset(norm(a) for a in HIT_ALIASES["list"])


def _is_header_row(r) -> bool:
    """記録の途中に入った見出しの行か。"""
    if not any(norm(c) in _LIST_NAMES for c in r):     # 早い見分け（1行ずつ全部は当てない）
        return False
    try:
        m = map_header(r)
    except ValueError:
        return False
    return "list" in m and "ts" in m and len(m) >= 4


def read_lines(path):
    """ファイルを行に分ける。

    - 追記の途中の最後の行（改行で終わっていない行）は読まない
    - NUL（止まり方が悪かった時に入る）は消す
    - 行ごとに UTF-8 で読み、だめなら cp932（古い行と新しい行で字の形が違っても読む）
    返す物: (行のリスト, 読まなかった最後の行の数, cp932 で読んだ行の数)
    """
    with open(path, "rb") as f:
        data = f.read()
    lines = data.split(b"\n")
    partial = 0
    if lines and lines[-1] == b"":
        lines.pop()
    elif lines:
        lines.pop()
        partial = 1
    out, mixed = [], 0
    for i, b in enumerate(lines):
        if i == 0 and b.startswith(b"\xef\xbb\xbf"):
            b = b[3:]
        b = b.replace(b"\0", b"")
        try:
            s = b.decode("utf-8")
        except UnicodeDecodeError:
            s = _decode_odd(b)
            mixed += 1
        out.append(s.rstrip("\r") + "\n")
    return out, partial, mixed


def _decode_odd(b):
    """UTF-8 として読めない1行を読む。

    こわれた字が少しだけの UTF-8 の行（半分で切れた絵文字など）を、丸ごと cp932 として
    読むと全部の字が化けて「商品棚」も読めなくなる。UTF-8 として読めない所が、英数でない
    バイトの 1/4 以下なら UTF-8 の行と見て、こわれた所だけ「?」の印にする。
    """
    u = b.decode("utf-8", errors="replace")
    high = sum(1 for c in b if c >= 0x80)
    if u.count("\ufffd") * 4 <= high:
        return u
    return b.decode("cp932", errors="replace")


_HUGE_FIELD = 20000
_ASIN_RE = re.compile(r"[A-Z0-9]{10}")
_ROW_START_RE = re.compile(r"\n\d{4}[-/]\d{1,2}[-/]\d{1,2}[T ]\d{1,2}:\d{2}")


def read_hits_file(path, cfg, override=None):
    """1つの hits の CSV を読んで、商品棚の行だけを返す。

    返す物: (行のリスト, 読んだ様子)。行は dict（ts・model・title・price…）。
    列が足りない・ずれている時は、行を返さず problem に理由を書く
    （まちがった数字を出すより、出さない）。
    """
    info = {"file": os.path.basename(path), "rows": 0, "shelf_rows": 0, "skipped": 0,
            "partial": 0, "mixed": 0, "longer": 0, "shorter": 0, "reheader": 0,
            "shelf_shorter": 0, "shifted": 0, "asin_bad": 0, "swallowed": 0,
            "header": None, "mapping": {}, "fuzzy": {}, "problem": "", "warnings": []}
    try:
        lines, info["partial"], info["mixed"] = read_lines(path)
    except OSError as e:
        info["problem"] = "開けない: %s" % e
        return [], info
    csv.field_size_limit(10 ** 7)
    reader = csv.reader(lines)
    try:
        first = next(reader)
    except StopIteration:
        info["problem"] = "空のファイル"
        return [], info
    except csv.Error as e:
        info["problem"] = "CSV として読めない: %s" % e
        return [], info

    ov = override or {}
    fuzzy = []
    headerless = (bool(ov) and all(isinstance(ov.get(k), int) for k in REQUIRED)
                  and ov["ts"] < len(first) and parse_ts(first[ov["ts"]]) is not None)
    if headerless:
        header, mapping, pending = None, dict((k, v) for k, v in ov.items() if isinstance(v, int)), [first]
    else:
        header, pending = first, []
        try:
            mapping = map_header(header, HIT_ALIASES, override, fuzzy)
        except ValueError as e:              # --columns の名前がこのファイルの見出しに無い
            info["header"] = header
            info["problem"] = str(e)
            return [], info
    info["header"] = header

    def describe(mp, hd):
        return {k: (hd[v] if hd is not None and v < len(hd) else "列%d" % v)
                for k, v in mp.items()}

    info["mapping"] = describe(mapping, header)
    info["fuzzy"] = {k: info["mapping"][k] for k in fuzzy}
    missing = [k for k in REQUIRED if k not in mapping]
    if missing:
        info["problem"] = ("見つからない列: %s（見出しの名前が違うか、1行目が見出しでない）。"
                           "inspect で見出しを見て、--columns で教えてください"
                           % "・".join(HIT_ALIASES[k][0] for k in missing))
        return [], info

    def cell(r, field):
        i = mapping.get(field)
        if i is None or i >= len(r):
            return ""
        return r[i]

    want = norm(cfg["list_name"])
    rows, url_bad, price_bad = [], 0, 0

    def rows_iter():
        for r in pending:
            yield r
        while True:
            try:
                yield next(reader)
            except StopIteration:
                return

    try:
        for r in rows_iter():
            if not r:
                continue
            if any(len(c) > _HUGE_FIELD for c in r):
                info["warnings"].append("こわれた行（閉じていない引用符かも）があり、そこから後ろは読んでいない")
                break
            ts = parse_ts(cell(r, "ts"))
            if ts is None and _is_header_row(r):
                # 途中でもう一度見出しが書かれた（列が足された時など）→ そこから当て直す
                header = r
                fuzzy = []
                try:
                    mapping = map_header(header, HIT_ALIASES, override, fuzzy)
                except ValueError as e:
                    info["problem"] = "途中の見出し: %s" % e
                    return [], info
                info["reheader"] += 1
                info["mapping"] = describe(mapping, header)
                info["fuzzy"].update({k: info["mapping"][k] for k in fuzzy})
                missing = [k for k in REQUIRED if k not in mapping]
                if missing:
                    info["problem"] = ("途中の見出しで見つからない列: "
                                       + "・".join(HIT_ALIASES[k][0] for k in missing))
                    return [], info
                continue
            info["rows"] += 1
            if header is not None:
                if len(r) > len(header):
                    info["longer"] += 1
                elif len(r) < len(header):
                    info["shorter"] += 1
            if norm(cell(r, "list")).strip("《》【】「」[]〈〉<> ") != want:
                continue
            url = cell(r, "url").strip()
            if any(w in url for w in cfg["skip_url_words"]):
                continue
            if ts is None:
                info["skipped"] += 1
                continue
            # 閉じていない引用符が、次の行を題名の中へ飲みこんだ形（中に「改行＋時刻」がある）
            eaten = sum(len(_ROW_START_RE.findall(c)) for c in r if "\n" in c)
            if eaten:
                info["swallowed"] += eaten
            if header is not None and len(r) < len(header):
                info["shelf_shorter"] += 1
            if url and not re.match(r"https?://", url, re.I):
                # URL の列に URL でない物が入っている＝この行は列がずれている。数えない
                # （数えると、別々の出品が「同じ URL」として1つにまとまってしまう）
                info["shifted"] += 1
                continue
            price = to_int(cell(r, "price"))
            if not url:
                url_bad += 1
            if price is None:
                price_bad += 1
            asin = cell(r, "asin").strip().upper()
            if asin and not _ASIN_RE.fullmatch(asin):
                # ASIN の形でない物（ずれた列の「1」や「-」）を、まとめる鍵に使わない
                info["asin_bad"] += 1
                asin = ""
            rows.append({
                "ts": ts,
                "site": site_of(cell(r, "site"), url),
                "model": cell(r, "model").strip(),
                "title": cell(r, "title").strip(),
                "price": price,
                "target": to_int(cell(r, "target")),
                "url": url,
                "asin": asin,
                "profit": to_int(cell(r, "profit")),
                "sell": to_int(cell(r, "sell")),
                "urgent": truthy(cell(r, "urgent")),
                "auction": truthy(cell(r, "auction")),
            })
    except csv.Error as e:
        info["warnings"].append("途中で CSV として読めなくなった（%s）。そこまでの行だけ使う" % e)

    n = len(rows)
    info["shelf_rows"] = n
    # 列がずれていないかの確かめ（ずれたまま数えない）
    shifted, seen_all = info["shifted"], n + info["shifted"]
    if seen_all >= 5 and (shifted + url_bad) > seen_all * 0.5:
        info["problem"] = ("URL の列の中身が URL でない行が %d／%d。列がずれているかも"
                           "（--columns で教えてください）" % (shifted + url_bad, seen_all))
    elif n >= 5 and price_bad > n * 0.5:
        info["problem"] = ("値段の列が数字でない行が %d／%d。列がずれているかも"
                           "（--columns で教えてください）" % (price_bad, n))
    if info["problem"]:
        info["shelf_rows"] = 0
        return [], info
    for k, name in sorted(info["fuzzy"].items()):
        info["warnings"].append(
            "見出し「%s」を「%s」として読んだ（呼び名がぴったりでない）。違う時は --columns で"
            "教える・合っている時は呼び名の表（HIT_ALIASES）に足すとこの知らせは消える"
            % (name, HIT_ALIASES[k][0]))
    if shifted:
        info["warnings"].append(
            "URL の列に URL でない物が入った商品棚の行が %d 行（列がずれた行かも）。数えていない" % shifted)
    if info["shelf_shorter"]:
        info["warnings"].append(
            "見出しより列が少ない商品棚の行が %d 行（古い形の行かも）。列が途中に足された形だと、"
            "その行は緊急・オークションなどをずれて読む" % info["shelf_shorter"])
    if info["asin_bad"]:
        info["warnings"].append(
            "ASIN の列の中身が ASIN の形でない商品棚の行が %d 行（ASIN なしとして型番でまとめた）"
            % info["asin_bad"])
    if price_bad:
        info["warnings"].append(
            "値段が読めない商品棚の行が %d 行（出品としては数えるが、値段と利益の計算には入らない）"
            % price_bad)
    if info["swallowed"]:
        info["warnings"].append(
            "引用符がこわれていて、後ろの行（%d 行ぶん）を題名の中へ飲みこんだ行がある。"
            "その行ぶんは数えられていない" % info["swallowed"])
    miss = [k for k in ("urgent", "auction") if k not in mapping]
    if info["longer"] and (miss or not override):
        info["warnings"].append(
            "見出しより列が多い行が %d 行（後から列が足された形かも）。%s"
            "見出しに無い列は --columns で番号を教えると読める" % (
                info["longer"],
                "「%s」の列が読めていない。" % "・".join(
                    HIT_ALIASES[k][0] for k in miss) if miss else ""))
    if info["mixed"]:
        info["warnings"].append("UTF-8 として読めない字がある行が %d 行（cp932 として読むか、"
                                "こわれた字だけ印に替えて読んだ）" % info["mixed"])
    if info["skipped"]:
        info["warnings"].append("時刻が読めずにとばした商品棚の行が %d 行" % info["skipped"])
    if url_bad:
        info["warnings"].append("URL が無い商品棚の行が %d 行（1行を1つの出品として数えた）" % url_bad)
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
        if isinstance(v, (list, tuple)):
            v = "\n".join(str(x) for x in v if isinstance(x, (str, int)) and str(x).strip())
        if v not in (None, ""):
            return v
    return None


def _looks_asin(s) -> bool:
    return bool(re.fullmatch(r"B0[A-Z0-9]{8}", str(s or "").strip().upper()))


def _shelf_entry(d, key_hint=""):
    asin = str(_pick(d, SHELF_ALIASES["asin"]) or "").strip().upper()
    model = str(_pick(d, SHELF_ALIASES["model"]) or "").strip()
    hint = str(key_hint or "").strip()
    if not asin and _looks_asin(hint):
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
    if depth > 8:
        return
    if isinstance(obj, list):
        for x in obj:
            _walk_shelf(x, out, key_hint, depth + 1)      # 入れ物の名前（型番）を中へ渡す
    elif isinstance(obj, dict):
        # 文字や数字、文字の並び（kws など）を持つ項目だけを、この行の中身として見る
        flat = {k: v for k, v in obj.items()
                if not isinstance(v, dict)
                and not (isinstance(v, list) and any(isinstance(x, (dict, list)) for x in v))}
        looks = any(_pick(flat, SHELF_ALIASES[k]) is not None for k in ("asin", "need", "sell"))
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
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    out = []
    _walk_shelf(data, out)
    return out


def read_shelf_csv(path):
    """商品棚スプシ「メイン」を CSV にした物（見出しは1行目）。"""
    lines, _partial, _mixed = read_lines(path)
    out = []
    for d in csv.DictReader(lines):
        e = _shelf_entry({k: v for k, v in d.items() if k})
        if e:
            out.append(e)
    return out


_MODEL_SPLIT = re.compile(r"[\n,、/|・;]+")


class Shelf:
    """商品棚の控えを、ASIN と型番で引けるようにした物。"""

    def __init__(self, entries=()):
        self.rows = 0
        self.by_asin = {}
        self.by_whole = defaultdict(list)     # 型番の欄そのまま
        self.by_part = defaultdict(list)      # 「、」「/」などで分けた1つずつ
        self._memo = {}
        seen_whole, seen_part = set(), set()
        for e in entries:
            self.rows += 1
            if e["asin"]:
                self.by_asin.setdefault(e["asin"], e)
            text = unicodedata.normalize("NFKC", e["model"] or "")
            whole = model_key(text)
            if whole and (whole, id(e)) not in seen_whole:
                seen_whole.add((whole, id(e)))
                self.by_whole[whole].append(e)
            for word in _MODEL_SPLIT.split(text):
                k = model_key(word)
                if len(k) < 3 or k == whole or (k, id(e)) in seen_part:
                    continue
                seen_part.add((k, id(e)))
                self.by_part[k].append(e)

    def __len__(self):
        return self.rows

    def find(self, asin, model, target=None):
        """(控えの行 か None, 同じ型番の ASIN の候補)。

        - 通知の行に ASIN があれば ASIN だけで引く（型番では探し直さない）
        - 型番がちょうど1行ならその行
        - 何行もある時は、仕入目標が通知の時の目標と同じ行が1つならその行。
          残った行の仕入目標と想定売値が全部同じなら、数字だけ使う（ASIN は決めない）
        """
        if asin:
            e = self.by_asin.get(asin)
            return e, [asin]
        k = model_key(model)
        memo = self._memo.get((k, target))
        if memo is None:
            memo = self._memo[(k, target)] = self._find_model(k, target)
        return memo

    def _find_model(self, k, target):
        cands = self.by_whole.get(k) or self.by_part.get(k) or []
        asins = list(dict.fromkeys(c["asin"] for c in cands if c["asin"]))
        if len(cands) == 1:
            return cands[0], asins
        if not cands:
            return None, asins
        pool = cands
        if target is not None:
            same = [c for c in cands if c["need"] == target]
            if len(same) == 1:
                return same[0], asins
            if same:
                pool = same
        nums = {(c["need"], c["sell"]) for c in pool}
        if len(nums) == 1 and pool[0]["need"] is not None and pool[0]["sell"] is not None:
            return dict(pool[0], asin="", name=""), asins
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


def _stats(listings, cfg, since=None):
    """出品の集まり → 数字。

    オークションと「安すぎ」は、値段・利益の計算から外す。
    since があれば、通知の回数はその時刻より後の分だけ数える。
    """
    buy = [x for x in listings if not x["auction"] and not x["cheap"]]
    prices = [x["price"] for x in buy if x["price"] is not None]
    withp = [x for x in buy if x["profit"] is not None]
    profits = [x["profit"] for x in withp]
    med = int(round(statistics.median(profits))) if profits else None
    return {
        "rings": sum(1 for x in listings for t in x["rings"] if since is None or t >= since),
        "listings": len(listings),
        "auctions": sum(1 for x in listings if x["auction"]),
        "cheap": sum(1 for x in listings if x["cheap"]),
        "avg_price": int(round(statistics.mean(prices))) if prices else None,
        "min_price": min(prices) if prices else None,
        "avg_profit": int(round(statistics.mean(profits))) if profits else None,
        "med_profit": med,
        "max_profit": max(profits) if profits else None,
        "profit_n": len(profits),
        "ok": sum(1 for p in profits if p >= cfg["good_profit"]),
        # 見込みの合計 = 真ん中の見込み利益 × 出品の数（飛びぬけた1個に引っぱられない）
        "score": max(0, med) * len(profits) if profits else 0,
        # 想定売値が分からず「少なくともこの額」で出した物が混ざっている
        "lb": any(x["lb"] for x in withp),
    }


def _tier(s30, mismatch, cfg):
    """優良候補の印。◎ 優良／○ 候補／△ 利益不明／－ 最近は鳴っていない・薄い。"""
    if s30["listings"] == 0:
        return "－"
    if s30["profit_n"] == 0:
        return "△"
    if (s30["profit_n"] >= cfg["good_listings"] and s30["ok"] >= cfg["good_ok"]
            and (s30["med_profit"] or 0) >= cfg["good_profit"]
            and mismatch < cfg["mismatch_rate"]):
        return "◎"
    if s30["ok"] >= 1:
        return "○"
    return "－"


def aggregate(rows, shelf=None, cfg=None, now=None, infos=None, warnings=None):
    """商品棚の通知の行 → ページ・CSV に出す形（dict）。"""
    cfg = dict(DEFAULTS, **(cfg or {}))
    shelf = shelf or Shelf()
    now = now or datetime.now(JST).replace(tzinfo=None)
    since = now - timedelta(days=cfg["days"])

    groups = {}
    for r in rows:
        entry, cand = shelf.find(r["asin"], r["model"], r["target"])
        asin = r["asin"] or (entry["asin"] if entry else "")
        key = asin or ("kw:" + model_key(r["model"]))
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"key": key, "asin": asin, "cand": {}, "entry": entry,
                               "models": Counter(), "listings": {}, "cand_last": None}
        if entry:
            g["entry"] = entry               # 新しい通知の時の行を使う
        if cand is not g["cand_last"]:       # 同じ並びを何度も足し直さない
            g["cand"].update(dict.fromkeys(cand))
            g["cand_last"] = cand
        if r["model"]:
            g["models"][r["model"]] += 1

        need = r["target"] if r["target"] is not None else (entry["need"] if entry else None)
        sell = r["sell"] if r["sell"] is not None else (entry["sell"] if entry else None)
        lb = False
        if r["profit"] is not None:
            profit = r["profit"]             # 通知の記録に見込み利益の列があれば、それを使う
        else:
            profit = est_profit(r["price"], need, sell, cfg)
            if profit is None and r["price"] is not None and need is not None:
                # 想定売値が分からない時は「少なくともこの額」（最低の粗利の小さい方で出す）
                profit = need + cfg["min_gross_low"] - r["price"]
                lb = True
        cheap = bool(not r["auction"] and r["price"] is not None and need
                     and r["price"] < need * cfg["cheap_ratio"])

        lk = url_key(r["url"]) or "row:%s:%s" % (r["ts"].isoformat(), r["title"])
        x = g["listings"].get(lk)
        if x is None:
            x = g["listings"][lk] = {"url": r["url"], "rings": []}
        # 同じ出品が値下げでまた鳴った時は、新しい値段で上書き（行は時刻の順に来る）
        x.update({"title": r["title"] or x.get("title", ""), "site": r["site"],
                  "price": r["price"], "profit": profit, "lb": lb,
                  "auction": r["auction"], "cheap": cheap,
                  "model_ok": _has_model(r["title"], r["model"])})
        x["rings"].append(r["ts"])

    first_all = rows[0]["ts"] if rows else None
    span_days = max(1.0, (now - first_all).total_seconds() / 86400) if first_all else 1.0

    items = []
    for g in groups.values():
        ls = sorted(g["listings"].values(), key=lambda x: x["rings"][-1], reverse=True)
        recent = [x for x in ls if x["rings"][-1] >= since]
        s30, sall = _stats(recent, cfg, since), _stats(ls, cfg)
        entry = g["entry"] or {}
        mismatch = (sum(1 for x in ls if not x["model_ok"]) / len(ls)) if ls else 0.0
        sites = Counter(x["site"] for x in ls)
        model = g["models"].most_common(1)[0][0] if g["models"] else (entry.get("model") or "")
        first = min(x["rings"][0] for x in ls)
        # 月に何個出るか = その型番が初めて鳴った日からの平均（30日より短い時は30日で割る。
        # 「最近」の日数（--days）を変えても、ここは30日のまま）
        own_days = max(30.0, (now - first).total_seconds() / 86400)
        months = defaultdict(lambda: {"rings": 0, "new": 0})
        for x in ls:
            months[x["rings"][0].strftime("%Y-%m")]["new"] += 1
            for t in x["rings"]:
                months[t.strftime("%Y-%m")]["rings"] += 1
        items.append({
            "key": g["key"],
            "asin": g["asin"],
            "cand": list(g["cand"]) if not g["asin"] else [],
            "model": model,
            "maker": entry.get("maker", ""),
            "name": entry.get("name", ""),
            "rank": entry.get("rank", ""),
            "need": entry.get("need"),
            "sell": entry.get("sell"),
            "tier": _tier(s30, mismatch, cfg),
            "d30": s30,
            "all": sall,
            "per_month": round(sall["listings"] / own_days * 30, 1),
            "months": [dict(m=k, **v) for k, v in sorted(months.items())],
            "first": first.strftime("%Y-%m-%d %H:%M"),
            "last": ls[0]["rings"][-1].strftime("%Y-%m-%d %H:%M"),
            "sites": dict(sites),
            "mismatch": round(mismatch, 2),
            "recent": [{
                "ts": x["rings"][-1].strftime("%m/%d %H:%M"),
                "site": x["site"], "title": x["title"], "price": x["price"],
                "profit": x["profit"], "lb": x["lb"], "url": x["url"],
                "rings": len(x["rings"]), "auction": x["auction"], "cheap": x["cheap"],
                "model_ok": x["model_ok"],
            } for x in ls[:cfg["recent_per_item"]]],
        })

    tier_order = {"◎": 0, "○": 1, "△": 2, "－": 3}
    items.sort(key=lambda i: (tier_order[i["tier"]], -i["d30"]["score"],
                              -i["d30"]["listings"], -i["all"]["listings"], i["model"]))
    for n, i in enumerate(items, 1):
        i["no"] = n

    warn = list(warnings or [])
    files = []
    for i in (infos or []):
        files.append({"file": i["file"], "rows": i["rows"], "shelf_rows": i["shelf_rows"],
                      "problem": i["problem"]})
        if i["problem"]:
            warn.append("%s は読めていない: %s" % (i["file"], i["problem"]))
        for w in i["warnings"]:
            warn.append("%s: %s" % (i["file"], w))
    return {
        "meta": {
            "made_at": now.strftime("%Y-%m-%d %H:%M"),
            "days": cfg["days"],
            "first_hit": first_all.strftime("%Y-%m-%d %H:%M") if first_all else "",
            "last_hit": rows[-1]["ts"].strftime("%Y-%m-%d %H:%M") if rows else "",
            "span_days": round(span_days, 1),
            "rings_all": len(rows),
            "rings_30": sum(1 for r in rows if r["ts"] >= since),
            "items": len(items),
            "items_30": sum(1 for i in items if i["d30"]["listings"]),
            "good": sum(1 for i in items if i["tier"] == "◎"),
            "maybe": sum(1 for i in items if i["tier"] == "○"),
            "unknown": sum(1 for i in items if i["tier"] == "△"),
            "shelf_rows": len(shelf),
            "files": files,
            "warnings": warn,
            "rule": {k: cfg[k] for k in ("margin_rate", "min_gross", "min_gross_low",
                                         "low_sell_line", "good_profit", "good_listings",
                                         "good_ok", "mismatch_rate", "cheap_ratio")},
        },
        "items": items,
    }


# ---------------------------------------------------------------------------
# CSV（スプシに貼れる形）
# ---------------------------------------------------------------------------

def csv_head(days=30):
    d = "%d日" % days
    return ["順位", "印", "型番", "ASIN", "メーカー", "ランク",
            "通知回数(%s)" % d, "出品の数(%s)" % d, "利益が取れる出品(%s)" % d,
            "平均の見込み利益(%s)" % d, "見込み利益の真ん中(%s)" % d,
            "見込みの合計(%s・真ん中×個数)" % d,
            "通知回数(累計)", "出品の数(累計)", "月あたりの出品(初めて鳴った日から)",
            "平均の見込み利益(累計)", "平均の出品の値段(累計)", "一番安い値段(累計)",
            "仕入目標(今の控え)", "想定売値(今の控え)", "最後に鳴った日",
            "メルカリ(累計)", "ヤフフリ(累計)", "題名に型番なしの割合(累計)", "Amazon", "Keepa"]


CSV_HEAD = csv_head()


def _blank(v):
    return "" if v is None else v


def _text(v):
    """表に貼った時に式として動かないようにする（= + - @ で始まる文字）。"""
    s = str(v or "")
    return "'" + s if s[:1] in ("=", "+", "-", "@") else s


def csv_rows(result):
    yield csv_head(result["meta"].get("days", 30))
    for i in result["items"]:
        a = i["asin"]
        d, al = i["d30"], i["all"]
        yield [i["no"], i["tier"], _text(i["model"]), _text(a or "／".join(i["cand"])),
               _text(i["maker"]), _text(i["rank"]),
               d["rings"], d["listings"], d["ok"],
               _blank(d["avg_profit"]), _blank(d["med_profit"]), d["score"],
               al["rings"], al["listings"], i["per_month"],
               _blank(al["avg_profit"]), _blank(al["avg_price"]), _blank(al["min_price"]),
               _blank(i["need"]), _blank(i["sell"]), i["last"],
               i["sites"].get("メルカリ", 0), i["sites"].get("ヤフフリ", 0), i["mismatch"],
               "https://www.amazon.co.jp/dp/" + a if a else "",
               "https://keepa.com/#!product/5-" + a if a else ""]


def csv_text(result) -> str:
    import io
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\r\n").writerows(csv_rows(result))
    return buf.getvalue()


def write_csv(result, path):
    with open(path, "w", encoding="utf-8-sig", errors="replace", newline="") as f:
        f.write(csv_text(result))
