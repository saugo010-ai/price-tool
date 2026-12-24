"""商品棚の通知の集計を作る・記録の形を確かめる。

使い方:
  python3 -m shelf_stats build   --logs <爆速通知の logs> --out <出す先>
  python3 -m shelf_stats inspect --logs <爆速通知の logs>

どちらも logs の中は読むだけ（書くのは --out の中だけ）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile

from . import core

HERE = os.path.dirname(os.path.abspath(__file__))


def _load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _hits_paths(a):
    paths = list(a.hits or [])
    if a.logs:
        paths += core.find_hits_files(a.logs)
    return sorted(set(paths))


def _load_shelf(a):
    """(Shelf, どこから読んだかの言葉)。無ければ空の Shelf。"""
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
        with os.fdopen(fd, "w", encoding=encoding, newline="") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def render_page(result):
    with open(os.path.join(HERE, "page_template.html"), encoding="utf-8") as f:
        tpl = f.read()
    data = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    # </script> や HTML の注釈の始まりを、データの中に作らない
    data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return tpl.replace("/*DATA*/", data)


def cmd_build(a):
    cfg = dict(core.DEFAULTS)
    if a.config:
        cfg.update(_load_json(a.config))
    if a.days:
        cfg["days"] = a.days
    override = _load_json(a.columns) if a.columns else None
    paths = _hits_paths(a)
    if not paths:
        print("hits*.csv が見つかりません（--logs か --hits を見直してください）", file=sys.stderr)
        return 2
    rows, infos = core.read_hits(paths, cfg, override)
    bad = [i for i in infos if i["problem"] and not i["shelf_rows"]]
    for i in bad:
        print("読めなかった: %s … %s" % (i["file"], i["problem"]), file=sys.stderr)
    if len(bad) == len(infos):
        print("どのファイルも読めませんでした。inspect で形を見てください。", file=sys.stderr)
        return 2
    shelf, shelf_from = _load_shelf(a)
    now = core.parse_ts(a.now) if a.now else None
    result = core.aggregate(rows, shelf, cfg, now)
    if a.sample:
        result["meta"]["sample"] = True
    os.makedirs(a.out, exist_ok=True)
    write_atomic(os.path.join(a.out, "shelf_stats.json"),
                 json.dumps(result, ensure_ascii=False, indent=1))
    write_atomic(os.path.join(a.out, "index.html"), render_page(result))
    tmp_csv = os.path.join(a.out, ".tmp_shelf_stats.csv")
    core.write_csv(result, tmp_csv)
    os.replace(tmp_csv, os.path.join(a.out, "shelf_stats.csv"))
    m = result["meta"]
    print("商品棚の通知 %d 回（最近%d日 %d 回）・型番 %d・◎ %d・○ %d・△ %d／控え %d 行%s → %s" % (
        m["rings_all"], m["days"], m["rings_30"], m["items"], m["good"], m["maybe"],
        m["unknown"], m["shelf_rows"], "（%s）" % shelf_from if shelf_from else "（控えなし）",
        a.out))
    if rows and m["unknown"] == m["items_30"] and m["items_30"]:
        print("注意: 利益が1つも出せていません。控え（--shelf-json／--shelf-csv）か、"
              "hits.csv の仕入目標・想定売値の列を inspect で確かめてください。", file=sys.stderr)
    return 0


def cmd_inspect(a):
    """記録の形を見るだけ。何も書かない。値段や題名の中身は3行だけ出す。"""
    cfg = dict(core.DEFAULTS)
    override = _load_json(a.columns) if a.columns else None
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
        missing = [k for k in core.HIT_ALIASES if k not in info["mapping"]]
        print("  当たらなかった項目: %s" % ("・".join(missing) or "なし"))
        print("  行 %d／商品棚の行 %d／とばした行 %d%s" % (
            info["rows"], info["shelf_rows"], info["skipped"],
            "／問題: " + info["problem"] if info["problem"] else ""))
        for r in rows[-3:]:
            print("   例: %s｜%s｜%s｜%s円｜目標 %s｜%s" % (
                r["ts"], r["site"], r["model"], r["price"], r["target"], r["title"][:30]))
    shelf, shelf_from = _load_shelf(a)
    print("■ 商品棚の控え: %s（ASIN %d・型番の言葉 %d）" % (
        shelf_from or "なし", len(shelf.by_asin), len(shelf.by_model)))
    for e in list(shelf.by_asin.values())[:3]:
        print("   例: %s" % json.dumps(e, ensure_ascii=False))
    print("商品棚の行の合計: %d" % total)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="shelf_stats", description="商品棚の通知の集計（優良候補）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("build", "inspect"):
        p = sub.add_parser(name)
        p.add_argument("--logs", help="爆速通知の logs フォルダ（hits*.csv と shelf_cache.json を読む）")
        p.add_argument("--hits", nargs="*", help="hits の CSV を直に指す時")
        p.add_argument("--shelf-json", help="商品棚の控え（shelf_cache.json）")
        p.add_argument("--shelf-csv", help="商品棚スプシ「メイン」を CSV にした物")
        p.add_argument("--columns", help="列の当て直し（JSON。例 {\"price\": \"値段\", \"ts\": 0}）")
        if name == "build":
            p.add_argument("--out", required=True, help="出す先のフォルダ")
            p.add_argument("--config", help="決まりの数字の上書き（JSON）")
            p.add_argument("--days", type=int, help="最近として数える日数（既定 30）")
            p.add_argument("--now", help="今の時刻の代わり（試験用）")
            p.add_argument("--sample", action="store_true", help="ページに「見本」の帯を出す")
    a = ap.parse_args(argv)
    return cmd_build(a) if a.cmd == "build" else cmd_inspect(a)


if __name__ == "__main__":
    sys.exit(main())
