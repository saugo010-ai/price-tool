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


def render_page(result):
    with open(os.path.join(HERE, "page_template.html"), encoding="utf-8") as f:
        tpl = f.read()
    data = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    # </script> や HTML の注釈の始まりを、データの中に作らない
    data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return tpl.replace("/*DATA*/", data)


def _prev_rings(out_dir):
    """前に作った時の通知の回数（無ければ None）。"""
    try:
        return int(_load_json(os.path.join(out_dir, "shelf_stats.json"))["meta"]["rings_all"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _stop(msg):
    print("作りませんでした: " + msg, file=sys.stderr)
    return 2


def cmd_build(a):
    cfg = dict(core.DEFAULTS)
    try:
        if a.config:
            cfg.update(_load_json(a.config))
        override = _load_json(a.columns) if a.columns else None
    except (OSError, ValueError) as e:
        return _stop("設定のファイルが読めない（%s）" % e)
    if a.days:
        cfg["days"] = a.days
    paths = _hits_paths(a)
    if not paths:
        return _stop("hits*.csv が見つかりません（--logs か --hits を見直してください）")
    try:
        rows, infos = core.read_hits(paths, cfg, override)
    except ValueError as e:                      # --columns の書きまちがい
        return _stop(str(e))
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
    prev = _prev_rings(a.out)
    if prev and len(rows) < prev * 0.5 and not a.force:
        return _stop("通知の回数が前の半分より少ない（前 %d → 今 %d）。記録のファイルが"
                     "読めていないかも。これで正しい時は --force" % (prev, len(rows)))

    warnings = []
    try:
        shelf, shelf_from = _load_shelf(a)
    except (OSError, ValueError) as e:
        return _stop("商品棚の控えが読めない（%s）。書いている途中だったかも＝次の回でもう一度" % e)
    if shelf_from and not len(shelf):
        warnings.append("商品棚の控え（%s）から1行も拾えていない＝利益は「少なくとも」の額だけ"
                        % os.path.basename(shelf_from))
    elif not shelf_from:
        warnings.append("商品棚の控えが無い＝利益は「少なくとも」の額だけ")

    now = core.parse_ts(a.now) if a.now else None
    result = core.aggregate(rows, shelf, cfg, now, infos, warnings)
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
    for w in warnings:
        print("注意: " + w, file=sys.stderr)
    return 1 if bad else 0


def cmd_inspect(a):
    """記録の形を見るだけ。何も書かない。値段や題名の中身は3行だけ出す。"""
    cfg = dict(core.DEFAULTS)
    try:
        override = _load_json(a.columns) if a.columns else None
    except (OSError, ValueError) as e:
        print("--columns のファイルが読めない（%s）" % e)
        return 2
    paths = _hits_paths(a)
    if not paths:
        print("hits*.csv が見つかりません")
        return 2
    total = 0
    for p in paths:
        try:
            rows, info = core.read_hits_file(p, cfg, override)
        except ValueError as e:
            print("■ %s\n  %s" % (p, e))
            continue
        total += len(rows)
        print("■ %s" % p)
        print("  見出し: %s" % (info["header"],))
        print("  当てた列: %s" % json.dumps(info["mapping"], ensure_ascii=False))
        missing = [k for k in core.HIT_ALIASES if k not in info["mapping"]]
        print("  当たらなかった項目: %s" % ("・".join(missing) or "なし"))
        print("  行 %d／商品棚の行 %d／時刻が読めずとばした %d／見出しより列が多い行 %d・少ない行 %d"
              "／途中の見出し %d／追記の途中で読まなかった行 %d" % (
                  info["rows"], info["shelf_rows"], info["skipped"], info["longer"],
                  info["shorter"], info["reheader"], info["partial"]))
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


def main(argv=None):
    ap = argparse.ArgumentParser(prog="shelf_stats", description="商品棚の通知の集計（優良候補）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("build", "inspect"):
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
    a = ap.parse_args(argv)
    return cmd_build(a) if a.cmd == "build" else cmd_inspect(a)


if __name__ == "__main__":
    sys.exit(main())
