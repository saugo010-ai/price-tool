"""商品棚の通知の集計を作る・記録の形を確かめる。

使い方:
  python3 -m shelf_stats build   --logs <爆速通知の logs> --out <出す先>
  python3 -m shelf_stats inspect --logs <爆速通知の logs>

どちらも logs の中は読むだけ（書くのは --out の中だけ）。

build の終わりの数字:
  0 = 作った
  1 = 作ったが、読めないファイルがあった（ページの上に知らせが出る）
  2 = 作らなかった（前のページはそのまま残る）
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import traceback

from . import core

HERE = os.path.dirname(os.path.abspath(__file__))


def _load_json(path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def _hits_paths(a):
    paths = list(a.hits or [])
    if a.logs:
        paths += core.find_hits_files(a.logs)
    return sorted(set(paths))


def _load_shelf(a):
    """(Shelf, どこから読んだかの言葉)。無ければ空の Shelf。読めない時は例外。"""
    if a.shelf_csv:
        return core.Shelf(core.read_shelf_csv(a.shelf_csv)), a.shelf_csv
    path = a.shelf_json
    if not path and a.logs:
        cand = os.path.join(a.logs, "shelf_cache.json")
        if os.path.exists(cand):
            path = cand
    if path:
        return core.Shelf(core.read_shelf_json(path)), path
    return core.Shelf(), ""


def write_atomic(path, text, encoding="utf-8"):
    """途中の形のファイルを見せない（別の名前で書いてから入れ替える）。"""
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp_", suffix=os.path.basename(path))
    try:
        # 題名にこわれた字（半分だけの絵文字など）があっても、書く所で止まらない
        with os.fdopen(fd, "w", encoding=encoding, errors="replace", newline="") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


class Stop(Exception):
    """作らずに終わる理由（終わりの数字 2）。"""


def _settings(a):
    """(決まりの数字, 列の当て直し, 今の時刻の代わり)。形がおかしければ Stop。"""
    cfg = dict(core.DEFAULTS)
    try:
        user = _load_json(a.config) if getattr(a, "config", None) else {}
        override = _load_json(a.columns) if a.columns else None
    except (OSError, ValueError) as e:
        raise Stop("設定のファイルが読めない（%s）" % e)
    if not isinstance(user, dict):
        raise Stop("--config は {\"名前\": 値} の形で")
    for k, v in user.items():
        if k not in core.DEFAULTS:
            raise Stop("--config の「%s」は知らない名前です（使える名前: %s）"
                       % (k, "・".join(core.DEFAULTS)))
        d = core.DEFAULTS[k]
        if isinstance(d, str):
            ok = isinstance(v, str) and bool(v.strip())
        elif isinstance(d, list):
            ok = isinstance(v, list) and all(isinstance(x, str) and x for x in v)
        else:
            ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
            if ok and isinstance(d, int) and k in ("days", "good_listings", "good_ok",
                                                   "recent_per_item"):
                ok = isinstance(v, int) and v >= 1
        if not ok:
            raise Stop("--config の「%s」の値の形がおかしい（%r）" % (k, v))
        cfg[k] = v
    days = getattr(a, "days", None)
    if days is not None:
        if days < 1:
            raise Stop("--days は 1 以上で")
        cfg["days"] = days
    try:
        core.check_override(override)
    except ValueError as e:
        raise Stop(str(e))
    now = None
    if getattr(a, "now", None):
        now = core.parse_ts(a.now)
        if now is None:
            raise Stop("--now の時刻が読めない（%s）" % a.now)
    return cfg, override, now


def _inside(child, parent) -> bool:
    c, p = os.path.realpath(child), os.path.realpath(parent)
    return c == p or c.startswith(p.rstrip(os.sep) + os.sep)


def page_data(result, cfg):
    """ページに埋める形。最近は鳴っていない型番の「最近の出品」は1つだけにして、軽くする。"""
    items = []
    for i in result["items"]:
        if not i["d30"]["listings"] and len(i["recent"]) > 1:
            i = dict(i, recent=i["recent"][:1])
        items.append(i)
    return {"meta": result["meta"], "items": items}


def render_page(result, cfg=None):
    with open(os.path.join(HERE, "page_template.html"), encoding="utf-8") as f:
        tpl = f.read()
    data = json.dumps(page_data(result, cfg), ensure_ascii=False, separators=(",", ":"))
    # </script> や HTML の注釈の始まりを、データの中に作らない
    data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return tpl.replace("/*DATA*/", data)


def _prev_meta(out_dir):
    """前に作った時の (通知の回数, 控えの行の数)。無ければ (None, None)。"""
    try:
        m = _load_json(os.path.join(out_dir, "shelf_stats.json"))["meta"]
        return int(m["rings_all"]), int(m.get("shelf_rows") or 0)
    except (OSError, ValueError, KeyError, TypeError):
        return None, None


def _stop(msg):
    print("作りませんでした: " + msg, file=sys.stderr)
    return 2


def cmd_build(a):
    try:
        cfg, override, now = _settings(a)
    except Stop as e:
        return _stop(str(e))
    # 爆速通知の logs の中へは、何があっても書かない
    for src in [a.logs] + [os.path.dirname(os.path.abspath(h)) for h in (a.hits or [])]:
        if src and _inside(a.out, src):
            return _stop("出す先（--out）が、記録のフォルダ（%s）の中です。別の場所にしてください" % src)
    paths = _hits_paths(a)
    if not paths:
        return _stop("hits*.csv が見つかりません（--logs か --hits を見直してください）")
    rows, infos = core.read_hits(paths, cfg, override)
    for i in infos:
        print("  %s: 行 %d／商品棚 %d／時刻が読めずとばした %d%s" % (
            i["file"], i["rows"], i["shelf_rows"], i["skipped"],
            "／読めていない: " + i["problem"] if i["problem"] else ""), file=sys.stderr)
        for w in i["warnings"]:
            print("    注意: " + w, file=sys.stderr)
    bad = [i for i in infos if i["problem"]]

    # まちがった数字や空のページで、前の良いページを上書きしない
    skipped = sum(i["skipped"] for i in infos)
    if not rows and not a.allow_empty:
        return _stop("商品棚の行が1つも読めていません。inspect で形を見てください"
                     "（本当にまだ0行なら --allow-empty）")
    if skipped > (len(rows) + skipped) * 0.2:
        return _stop("時刻が読めない商品棚の行が多すぎます（%d／%d）。時刻の列か形を見てください"
                     % (skipped, len(rows) + skipped))
    prev, prev_shelf = _prev_meta(a.out)
    if prev and len(rows) < prev * 0.5 and not a.force:
        return _stop("通知の回数が前の半分より少ない（前 %d → 今 %d）。記録のファイルが"
                     "読めていないかも。これで正しい時は --force" % (prev, len(rows)))

    warnings = []
    try:
        shelf, shelf_from = _load_shelf(a)
    except (OSError, ValueError) as e:
        return _stop("商品棚の控えが読めない（%s）。書いている途中だったかも＝次の回でもう一度" % e)
    # 控えが急に減った・消えた時も、前のページを残す（利益が黙って「少なくとも」の額に落ちる）
    if prev_shelf and len(shelf) < prev_shelf * 0.5 and not a.force:
        return _stop("商品棚の控えの行が前の半分より少ない（前 %d → 今 %d）。控えが読めていないかも。"
                     "これで正しい時は --force" % (prev_shelf, len(shelf)))
    if shelf_from and not len(shelf):
        warnings.append("商品棚の控え（%s）から1行も拾えていない＝利益は「少なくとも」の額だけ"
                        % os.path.basename(shelf_from))
    elif not shelf_from:
        warnings.append("商品棚の控えが無い＝利益は「少なくとも」の額だけ")

    result = core.aggregate(rows, shelf, cfg, now, infos, warnings)
    if a.sample:
        result["meta"]["sample"] = True
    # 3つとも先に作り終えてから入れ替える（途中で止まって、3つの中身が食い違わないように）
    try:
        made = [("shelf_stats.json", json.dumps(result, ensure_ascii=False, separators=(",", ":")),
                 "utf-8"),
                ("index.html", render_page(result, cfg), "utf-8"),
                ("shelf_stats.csv", core.csv_text(result), "utf-8-sig")]
        os.makedirs(a.out, exist_ok=True)
        for name, text, enc in made:
            write_atomic(os.path.join(a.out, name), text, enc)
    except OSError as e:
        return _stop("書けない（%s）" % e)
    m = result["meta"]
    print("商品棚の通知 %d 回（最近%d日 %d 回）・型番 %d・◎ %d・○ %d・△ %d／控え %d 行%s → %s" % (
        m["rings_all"], m["days"], m["rings_30"], m["items"], m["good"], m["maybe"],
        m["unknown"], m["shelf_rows"], "（%s）" % shelf_from if shelf_from else "（控えなし）",
        a.out))
    for w in warnings:
        print("注意: " + w, file=sys.stderr)
    return 1 if bad else 0


def cmd_inspect(a):
    """記録の形を見るだけ。何も書かない。値段や題名の中身は3行だけ出す。"""
    try:
        cfg, override, _now = _settings(a)
    except Stop as e:
        print(str(e))
        return 2
    paths = _hits_paths(a)
    if not paths:
        print("hits*.csv が見つかりません")
        return 2
    total = 0
    for p in paths:
        rows, info = core.read_hits_file(p, cfg, override)
        total += len(rows)
        print("■ %s" % p)
        print("  見出し: %s" % (info["header"],))
        print("  当てた列: %s" % json.dumps(info["mapping"], ensure_ascii=False))
        if info["fuzzy"]:
            print("  うち、呼び名がぴったりでない当たり（中身を必ず見る）: %s"
                  % json.dumps(info["fuzzy"], ensure_ascii=False))
        missing = [k for k in core.HIT_ALIASES if k not in info["mapping"]]
        print("  当たらなかった項目: %s" % ("・".join(missing) or "なし"))
        print("  行 %d／商品棚の行 %d／時刻が読めずとばした %d／見出しより列が多い行 %d・少ない行 %d"
              "（うち商品棚 %d）／途中の見出し %d／追記の途中で読まなかった行 %d" % (
                  info["rows"], info["shelf_rows"], info["skipped"], info["longer"],
                  info["shorter"], info["shelf_shorter"], info["reheader"], info["partial"]))
        if info["problem"]:
            print("  読めていない: " + info["problem"])
        for w in info["warnings"]:
            print("  注意: " + w)
        for r in rows[-3:]:
            print("   例: %s｜%s｜%s｜%s円｜目標 %s｜オークション %s｜%s｜%s" % (
                r["ts"], r["site"], r["model"], r["price"], r["target"],
                "はい" if r["auction"] else "いいえ", r["title"][:30], r["url"][:60]))
    try:
        shelf, shelf_from = _load_shelf(a)
    except (OSError, ValueError) as e:
        print("■ 商品棚の控えが読めない: %s" % e)
        return 2
    print("■ 商品棚の控え: %s（行 %d・ASIN %d・型番の言葉 %d）" % (
        shelf_from or "なし", len(shelf), len(shelf.by_asin),
        len(shelf.by_whole) + len(shelf.by_part)))
    many = sum(1 for v in shelf.by_whole.values() if len(v) > 1)
    if many:
        print("   同じ型番が2行より多い言葉: %d（通知の時の仕入目標で1行に決める）" % many)
    for e in list(shelf.by_asin.values())[:3]:
        print("   例: %s" % json.dumps(e, ensure_ascii=False))
    print("商品棚の行の合計: %d" % total)
    return 0


def cmd_detail(a):
    """1つの型番（か ASIN）の出品を全部出す。何も書かない。

    本物の記録と突き合わせる時に使う（hits.csv を手で数えた物・Discord の通知と比べる）。
    """
    try:
        cfg, override, now = _settings(a)
    except Stop as e:
        print(str(e))
        return 2
    cfg["recent_per_item"] = 10 ** 9            # 出品を全部出す
    paths = _hits_paths(a)
    if not paths:
        print("hits*.csv が見つかりません")
        return 2
    try:
        rows, infos = core.read_hits(paths, cfg, override)
        shelf, _from = _load_shelf(a)
    except (OSError, ValueError) as e:
        print("読めない: %s" % e)
        return 2
    result = core.aggregate(rows, shelf, cfg, now, infos)
    for w in result["meta"]["warnings"]:
        print("注意: " + w)
    want = core.model_key(a.model)
    hits = [i for i in result["items"]
            if want in (core.model_key(i["model"]), core.model_key(i["asin"]))]
    if not hits:
        hits = [i for i in result["items"] if want and want in core.model_key(i["model"])]
    if not hits:
        print("「%s」の型番（ASIN）は、商品棚の通知の中に見つかりません" % a.model)
        return 1

    def yen(v):
        return "－" if v is None else "{:,}円".format(v)

    for i in hits:
        d, al = i["d30"], i["all"]
        print("■ %s｜ASIN %s｜印 %s｜順位 %d" % (
            i["model"], i["asin"] or ("未定（候補 %s）" % "／".join(i["cand"]) if i["cand"] else "なし"),
            i["tier"], i["no"]))
        print("  控え: 仕入目標 %s・想定売値 %s・ランク %s" % (
            yen(i["need"]), yen(i["sell"]), i["rank"] or "－"))
        for label, s in (("最近%d日" % cfg["days"], d), ("全部", al)):
            print("  %s: 通知 %d 回・出品 %d 個（オークション %d・安すぎ %d）・利益を出せた %d 個・"
                  "利益が取れる %d 個・見込み利益 平均 %s／真ん中 %s／最大 %s・値段 平均 %s／最安 %s" % (
                      label, s["rings"], s["listings"], s["auctions"], s["cheap"], s["profit_n"],
                      s["ok"], yen(s["avg_profit"]), yen(s["med_profit"]), yen(s["max_profit"]),
                      yen(s["avg_price"]), yen(s["min_price"])))
        print("  初めて %s・最後 %s・月あたり %s 個・題名に型番なしの割合 %s" % (
            i["first"], i["last"], i["per_month"], i["mismatch"]))
        print("  出品（新しい順・値段は最後に鳴った時の物）:")
        for x in i["recent"]:
            marks = "".join(m for m, on in (("［オークション］", x["auction"]), ("［安すぎ］", x["cheap"]),
                                            ("［型番なし］", not x["model_ok"])) if on)
            print("   %s｜%s｜%s｜見込み %s%s｜%d回｜%s%s｜%s" % (
                x["ts"], x["site"], yen(x["price"]), yen(x["profit"]), "以上" if x["lb"] else "",
                x["rings"], marks, x["title"][:40], x["url"]))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="shelf_stats", description="商品棚の通知の集計（優良候補）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("build", "inspect", "detail"):
        p = sub.add_parser(name)
        p.add_argument("--logs", help="爆速通知の logs フォルダ（hits*.csv と shelf_cache.json を読む）")
        p.add_argument("--hits", nargs="*", help="hits の CSV を直に指す時")
        p.add_argument("--shelf-json", help="商品棚の控え（shelf_cache.json）")
        p.add_argument("--shelf-csv", help="商品棚スプシ「メイン」を CSV にした物")
        p.add_argument("--columns", help="列の当て直し（JSON。例 {\"price\": \"値段\", \"auction\": 12}）")
        if name == "build":
            p.add_argument("--out", required=True, help="出す先のフォルダ")
            p.add_argument("--config", help="決まりの数字の上書き（JSON）")
            p.add_argument("--days", type=int, help="最近として数える日数（既定 30）")
            p.add_argument("--now", help="今の時刻の代わり（試験用）")
            p.add_argument("--sample", action="store_true", help="ページに「見本」の帯を出す")
            p.add_argument("--allow-empty", action="store_true",
                           help="商品棚の行が0でも作る（始めたばかりの時）")
            p.add_argument("--force", action="store_true",
                           help="通知の回数が前の半分より少なくても作る")
        if name == "detail":
            p.add_argument("--model", required=True, help="見たい型番か ASIN（1つ）")
            p.add_argument("--config", help="決まりの数字の上書き（JSON）")
            p.add_argument("--days", type=int, help="最近として数える日数（既定 30）")
            p.add_argument("--now", help="今の時刻の代わり（試験用）")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):      # こわれた字（半分の絵文字）で、出す所で止まらない
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        return {"build": cmd_build, "inspect": cmd_inspect, "detail": cmd_detail}[a.cmd](a)
    except Exception:                            # 思わぬ止まり方も「作らなかった」の 2 にそろえる
        traceback.print_exc()
        print("作りませんでした: 思わぬ所で止まりました（上の記録を見てください）", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
