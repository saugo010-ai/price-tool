"""shelf_stats の試験。外へはつながない・本物の記録は読まない。

  python3 -m unittest discover -s tests -v
"""

import csv
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from shelf_stats import core                      # noqa: E402
from shelf_stats import __main__ as cli           # noqa: E402

NOW = datetime(2026, 12, 24, 12, 0)
HEAD = ["時刻", "リスト", "サイト", "型番", "タイトル", "価格", "仕入目標", "URL", "緊急", "オークション"]


def hit(ts, model="WH-1000XM4", price=10000, target=14000, url="https://jp.mercari.com/item/m1",
        lst="商品棚", site="mercari", title=None, urgent="", auction=""):
    return [ts, lst, site, model, title if title is not None else "ソニー %s 中古" % model,
            price, target, url, urgent, auction]


def urls(n):
    return "https://jp.mercari.com/item/m%d" % n


def quiet(fn, *a):
    """入口を、画面に何も出さずに動かす。(終わりの数字, 出た文)。"""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = fn(*a)
    return rc, out.getvalue() + err.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def write_hits(self, rows, name="hits.csv", head=HEAD, encoding="utf-8"):
        p = os.path.join(self.dir, name)
        with open(p, "w", encoding=encoding, newline="") as f:
            w = csv.writer(f)
            if head:
                w.writerow(head)
            w.writerows(rows)
        return p

    def write_raw(self, data, name="hits.csv"):
        p = os.path.join(self.dir, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def run_agg(self, rows, shelf_entries=(), cfg=None, override=None, **kw):
        p = self.write_hits(rows, **kw)
        got, infos = core.read_hits([p], dict(core.DEFAULTS, **(cfg or {})), override)
        return core.aggregate(got, core.Shelf(shelf_entries), cfg, NOW, infos), infos


def shelf_row(asin="B0AAAAAAAA", model="WH-1000XM4", need=14000, sell=25000, **kw):
    e = {"asin": asin, "model": model, "need": need, "sell": sell,
         "rank": "A", "maker": "ソニー", "name": ""}
    e.update(kw)
    return e


SHELF = [shelf_row()]


class TestSmall(unittest.TestCase):
    def test_to_int(self):
        self.assertEqual(core.to_int("12,800円"), 12800)
        self.assertEqual(core.to_int("¥9800"), 9800)
        self.assertEqual(core.to_int("１２８００"), 12800)
        self.assertEqual(core.to_int("12800.0"), 12800)
        self.assertEqual(core.to_int("-500"), -500)
        self.assertIsNone(core.to_int(""))
        self.assertIsNone(core.to_int("なし"))

    def test_to_int_is_strict(self):
        # ゆるく読むと、列を取り違えた時にまちがった数字が黙って出る
        for bad in ("1.2万", "12.800", "WH-1000XM4", "32%", "2026-12-20 10:00:00",
                    "https://jp.mercari.com/item/m1", float("nan"), float("inf"), True):
            self.assertIsNone(core.to_int(bad), bad)

    def test_truthy(self):
        for no in ("", "0", "0.0", "0円", "×", "通常", "N", "false", "なし", "-"):
            self.assertFalse(core.truthy(no), no)
        for yes in ("1", "1200", "1,200円", "TRUE", "🔨", "入札"):
            self.assertTrue(core.truthy(yes), yes)

    def test_parse_ts(self):
        want = datetime(2026, 12, 24, 16, 23, 5)
        for s in ("2026-12-24 16:23:05", "2026/12/24 16:23:05", "2026-12-24T16:23:05",
                  "2026-12-24T16:23:05+09:00", "2026-12-24T07:23:05Z",
                  "2026-12-24 16:23:05+0900", "2026-12-24 16:23:05 JST",
                  "2026年12月24日 16:23:05", "2026/12/24(木) 16:23:05",
                  "2026-12-24T02:23:05-05:00"):
            self.assertEqual(core.parse_ts(s), want, s)
        # 古い Python の fromisoformat が読めない形（記録の道具がよく書く形）
        self.assertEqual(core.parse_ts("2026-12-24 16:23:05,123"), want.replace(microsecond=123000))
        self.assertEqual(core.parse_ts("2026-12-24 16:23:05.5"), want.replace(microsecond=500000))
        self.assertEqual(core.parse_ts("2026-12-24 16:23"), want.replace(second=0))
        self.assertEqual(core.parse_ts("2026-12-24"), datetime(2026, 12, 24))
        for bad in ("きのう", "", "2026-13-40 10:00", "12800", "商品棚"):
            self.assertIsNone(core.parse_ts(bad), bad)

    def test_url_key(self):
        self.assertEqual(core.url_key("https://jp.mercari.com/item/m1?afid=1#top"),
                         "https://jp.mercari.com/item/m1")
        self.assertEqual(core.url_key("https://paypayfleamarket.yahoo.co.jp/item/z1?x=1"),
                         "https://paypayfleamarket.yahoo.co.jp/item/z1")
        # 番号が ? の後ろにある店は、? の後ろを外さない（別の出品を1つにしない）
        self.assertNotEqual(core.url_key("https://shop.example/view?id=1"),
                            core.url_key("https://shop.example/view?id=2"))

    def test_site_of(self):
        self.assertEqual(core.site_of("", "https://jp.mercari.com/item/m1"), "メルカリ")
        self.assertEqual(core.site_of("", "https://paypayfleamarket.yahoo.co.jp/item/z1"), "ヤフフリ")
        self.assertEqual(core.site_of("flea", ""), "ヤフフリ")

    def test_est_profit(self):
        c = core.DEFAULTS
        # 14,000 + max(25,000×18%=4,500, 2,500) − 10,000
        self.assertEqual(core.est_profit(10000, 14000, 25000, c), 8500)
        # 売値1万円以下は最低の粗利 2,000円: 3,000 + max(1,440, 2,000) − 2,500
        self.assertEqual(core.est_profit(2500, 3000, 8000, c), 2500)
        # 売値 12,000円: 12,000×18%=2,160 < 2,500 → 2,500
        self.assertEqual(core.est_profit(5000, 6000, 12000, c), 3500)
        self.assertIsNone(core.est_profit(5000, None, 12000, c))
        self.assertIsNone(core.est_profit(5000, 6000, None, c))


class TestHeader(unittest.TestCase):
    def test_target_vs_price(self):
        m = core.map_header(["通知時刻", "リスト名", "目標価格", "出品価格", "商品ページ"])
        self.assertEqual((m["ts"], m["target"], m["price"], m["url"]), (0, 2, 3, 4))

    def test_more_names(self):
        m = core.map_header(["時刻", "リスト", "検索KW", "価格", "商品URL"])
        self.assertEqual((m["model"], m["url"]), (2, 4))
        m = core.map_header(["時刻", "リスト", "ヒット語", "価格", "出品url"])
        self.assertEqual((m["model"], m["url"]), (2, 4))

    def test_lookalike_columns_are_not_taken(self):
        m = core.map_header(["通知した時刻", "出品日時", "リスト", "型番", "元の価格", "価格(税込)",
                             "目標利益", "利益率", "URL", "画像URL"])
        self.assertEqual(m["ts"], 0)
        self.assertEqual(m["price"], 5)
        self.assertNotIn("profit", m)            # 「利益率」「目標利益」を見込み利益と取らない
        self.assertNotIn("target", m)
        self.assertEqual(m["url"], 8)

    def test_override(self):
        m = core.map_header(["a", "b", "リスト", "c"], override={"price": 1, "ts": "a"})
        self.assertEqual((m["ts"], m["price"], m["list"]), (0, 1, 2))

    def test_override_number_past_header_is_kept(self):
        m = core.map_header(["時刻", "リスト"], override={"auction": 9})
        self.assertEqual(m["auction"], 9)

    def test_override_mistakes_raise(self):
        for ov in ({"price": "無い名前"}, {"nedan": 3}, {"price": -1}, {"price": 1.5},
                   {"price": True}):
            with self.assertRaises(ValueError, msg=str(ov)):
                core.map_header(["時刻", "リスト", "価格"], override=ov)


class TestRead(Base):
    def test_only_shelf_rows(self):
        res, infos = self.run_agg([
            hit("2026-12-20 10:00:00"),
            hit("2026-12-20 11:00:00", lst="マサト", url=urls(2)),
            hit("2026-12-20 12:00:00", lst="《商品棚》", url=urls(3)),
            hit("2026-12-20 13:00:00", lst="旧商品棚", url=urls(4)),
            hit("2026-12-20 14:00:00", lst="商品棚テスト", url=urls(5)),
        ])
        self.assertEqual(infos[0]["rows"], 5)
        self.assertEqual(res["meta"]["rings_all"], 2)

    def test_skip_test_rows_and_bad_time(self):
        res, infos = self.run_agg([
            hit("2026-12-20 10:00:00"),
            hit("2026-12-20 10:05:00", url="https://jp.mercari.com/item/m0000000001"),
            hit("こわれた時刻", url=urls(9)),
        ])
        self.assertEqual(res["meta"]["rings_all"], 1)
        self.assertEqual(infos[0]["skipped"], 1)
        self.assertTrue(any("時刻が読めず" in w for w in res["meta"]["warnings"]))

    def test_cp932_and_bom(self):
        p = self.write_hits([hit("2026-12-20 10:00:00")], name="hits_sjis.csv", encoding="cp932")
        got, infos = core.read_hits([p], core.DEFAULTS)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["title"], "ソニー WH-1000XM4 中古")
        p = self.write_hits([hit("2026-12-20 10:00:00")], name="hits_bom.csv", encoding="utf-8-sig")
        got, _ = core.read_hits([p], core.DEFAULTS)
        self.assertEqual(len(got), 1)

    def test_mixed_encoding_lines(self):
        def line(row, enc):
            b = io.StringIO()
            csv.writer(b, lineterminator="\n").writerow(row)
            return b.getvalue().encode(enc)
        data = (line(HEAD, "utf-8") + line(hit("2026-12-19 10:00:00", url=urls(1)), "cp932")
                + line(hit("2026-12-20 10:00:00", url=urls(2)), "utf-8"))
        got, infos = core.read_hits([self.write_raw(data)], core.DEFAULTS)
        self.assertEqual([r["title"] for r in got], ["ソニー WH-1000XM4 中古"] * 2)
        self.assertEqual(infos[0]["mixed"], 1)

    def test_no_header_reports_problem(self):
        p = self.write_hits([hit("2026-12-20 10:00:00")], head=None)
        got, infos = core.read_hits([p], core.DEFAULTS)
        self.assertEqual(got, [])
        self.assertIn("見つからない列", infos[0]["problem"])

    def test_no_header_with_columns_keeps_first_row(self):
        p = self.write_hits([hit("2026-12-20 09:00:00", url=urls(1)),
                             hit("2026-12-20 10:00:00", url=urls(2))], head=None)
        ov = {"ts": 0, "list": 1, "site": 2, "model": 3, "title": 4, "price": 5,
              "target": 6, "url": 7}
        got, _ = core.read_hits([p], core.DEFAULTS, ov)
        self.assertEqual(len(got), 2)

    def test_missing_model_or_url_column_is_a_problem(self):
        for drop in ("型番", "URL", "価格", "時刻"):
            i = HEAD.index(drop)
            head = [h for h in HEAD if h != drop]
            rows = [[c for k, c in enumerate(hit("2026-12-20 10:00:00")) if k != i]]
            p = self.write_hits(rows, head=head)
            got, infos = core.read_hits([p], core.DEFAULTS)
            self.assertEqual(got, [], drop)
            self.assertIn("見つからない列", infos[0]["problem"], drop)

    def test_rows_longer_than_header_warn_and_columns_fix_it(self):
        # 見出しは古いまま、行にだけ「緊急」「オークション」が足された形
        head = HEAD[:8]
        rows = [hit("2026-12-%02d 10:00:00" % d, price=1, url=urls(d), auction="1")
                for d in (18, 19, 20)]
        res, infos = self.run_agg(rows, SHELF, head=head)
        self.assertEqual(infos[0]["longer"], 3)
        self.assertTrue(any("オークション" in w for w in res["meta"]["warnings"]))
        # 番号で教えれば、見出しより後ろの列も読める
        res, infos = self.run_agg(rows, SHELF, head=head, override={"urgent": 8, "auction": 9})
        i = res["items"][0]
        self.assertEqual(i["d30"]["auctions"], 3)
        self.assertEqual(i["d30"]["profit_n"], 0)
        self.assertEqual(i["tier"], "△")
        self.assertEqual(res["meta"]["warnings"], [])

    def test_shifted_columns_are_rejected(self):
        # 見出しが「仕入目標」の列が入る前のまま → URL の列に数字が入る → 数えない
        head = [h for h in HEAD if h != "仕入目標"]
        rows = [hit("2026-12-%02d 10:00:00" % d, url=urls(d)) for d in range(10, 20)]
        p = self.write_hits(rows, head=head)
        got, infos = core.read_hits([p], core.DEFAULTS)
        self.assertEqual(got, [])
        self.assertIn("URL", infos[0]["problem"])

    def test_header_again_in_the_middle(self):
        old = [h for h in HEAD if h != "仕入目標"]
        p = os.path.join(self.dir, "hits.csv")
        with open(p, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(old)
            r = hit("2026-12-10 10:00:00", url=urls(1))
            w.writerow(r[:6] + r[7:])
            w.writerow(HEAD)
            w.writerow(hit("2026-12-20 10:00:00", url=urls(2), target=12345))
        got, infos = core.read_hits([p], core.DEFAULTS)
        self.assertEqual(infos[0]["reheader"], 1)
        self.assertEqual([r["url"] for r in got], [urls(1), urls(2)])
        self.assertEqual([r["target"] for r in got], [None, 12345])

    def test_same_row_in_two_files_counted_once(self):
        a = self.write_hits([hit("2026-12-20 10:00:00")], name="hits.csv")
        b = self.write_hits([hit("2026-12-20 10:00:00"),
                             hit("2026-12-21 10:00:00", url=urls(2))], name="hits_old.csv")
        got, _ = core.read_hits([a, b], core.DEFAULTS)
        self.assertEqual(len(got), 2)

    def test_short_rows_do_not_crash(self):
        p = os.path.join(self.dir, "hits.csv")
        with open(p, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(HEAD)
            w.writerow(["2026-12-20 10:00:00", "商品棚"])
            w.writerow([])
        got, infos = core.read_hits([p], core.DEFAULTS)
        self.assertEqual(len(got), 1)
        self.assertIsNone(got[0]["price"])
        self.assertEqual(infos[0]["shorter"], 1)

    def test_line_being_appended_is_not_read(self):
        # 追記の途中（改行がまだ無い行）は、値段が途中で切れているかもしれない
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(HEAD)
        w.writerow(hit("2026-12-20 10:00:00", url=urls(1)))
        data = buf.getvalue().encode("utf-8") + "2026-12-21 10:00:00,商品棚,mercari,WH-1000XM4,ソニー,1".encode("utf-8")
        got, infos = core.read_hits([self.write_raw(data)], core.DEFAULTS)
        self.assertEqual(len(got), 1)
        self.assertEqual(infos[0]["partial"], 1)

    def test_nul_bytes(self):
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(HEAD)
        w.writerow(hit("2026-12-20 10:00:00", url=urls(1)))
        data = buf.getvalue().encode("utf-8") + b"\0" * 64 + b"\n"
        buf = io.StringIO()
        csv.writer(buf, lineterminator="\n").writerow(hit("2026-12-21 10:00:00", url=urls(2)))
        data += buf.getvalue().encode("utf-8")
        got, _ = core.read_hits([self.write_raw(data)], core.DEFAULTS)
        self.assertEqual(len(got), 2)

    def test_unclosed_quote_does_not_crash(self):
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(HEAD)
        w.writerow(hit("2026-12-20 10:00:00", url=urls(1)))
        data = buf.getvalue().encode("utf-8") + b'2026-12-21 10:00:00,\xe5\x95\x86\xe5\x93\x81\xe6\xa3\x9a,"x\n'
        for d in range(22, 25):
            data += ("2026-12-%d 10:00:00,商品棚,mercari,WH-1000XM4,%s,1000,14000,%s,,\n"
                     % (d, "あ" * 9000, urls(d))).encode("utf-8")
        got, infos = core.read_hits([self.write_raw(data)], core.DEFAULTS)
        self.assertEqual(len(got), 1)
        self.assertTrue(any("こわれた行" in w for w in infos[0]["warnings"]))


class TestShelf(Base):
    def load(self, obj, name="s.json", raw=None):
        p = os.path.join(self.dir, name)
        with open(p, "wb") as f:
            f.write(raw if raw is not None else json.dumps(obj, ensure_ascii=False).encode("utf-8"))
        return core.Shelf(core.read_shelf_json(p))

    def test_json_shapes(self):
        row = {"asin": "B0AAAAAAAA", "need": 1000, "sell": 3000}
        shapes = [
            [dict(row, model="X-1")],
            {"rows": [{"ASIN": "B0AAAAAAAA", "型番": "X-1", "必要仕入れ値": "1,000", "想定売値": 3000}]},
            {"B0AAAAAAAA": {"model": "X-1", "need": 1000, "sell": 3000}},
            {"X-1": row},
            {"made": "2026-12-24", "items": {"x-1": [row]}},          # 型番が入れ物の名前
            {"limit": 70000, "sell": "x", "rows": [dict(row, model="X-1")]},   # 上の段に紛らわしい名前
            [dict(row, kws=["X-1", "X1"])],                            # 型番が並びで入っている
            {"a": {"b": {"c": {"d": {"e": [dict(row, model="X-1")]}}}}},
        ]
        for n, s in enumerate(shapes):
            sh = self.load(s, "s%d.json" % n)
            e, _cand = sh.find("", "x-1")
            self.assertIsNotNone(e, "形 %d" % n)
            self.assertEqual((e["asin"], e["need"], e["sell"]), ("B0AAAAAAAA", 1000, 3000), "形 %d" % n)

    def test_json_with_bom_and_nan(self):
        raw = b'\xef\xbb\xbf[{"asin":"B0AAAAAAAA","model":"X-1","need":NaN,"sell":3000}]'
        e, _ = self.load(None, raw=raw).find("", "X-1")
        self.assertIsNone(e["need"])
        self.assertEqual(e["sell"], 3000)

    def test_csv_main_sheet(self):
        p = os.path.join(self.dir, "main.csv")
        with open(p, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["ASIN", "商品画像", "分析結果", "メーカーorTransparency", "型番",
                        "必要仕入れ値", "想定売値"])
            w.writerow(["B0AAAAAAAA", "", "S", "壽屋", "KTOFG124", "7200", "13800"])
        sh = core.Shelf(core.read_shelf_csv(p))
        e, _ = sh.find("", "ktofg124")
        self.assertEqual((e["rank"], e["maker"], e["need"], e["sell"]), ("S", "壽屋", 7200, 13800))

    def test_same_model_different_numbers_is_not_joined(self):
        sh = core.Shelf([shelf_row(), shelf_row("B0BBBBBBBB", sell=30000)])
        e, cand = sh.find("", "WH-1000XM4")
        self.assertIsNone(e)
        self.assertEqual(sorted(cand), ["B0AAAAAAAA", "B0BBBBBBBB"])

    def test_same_model_target_picks_the_row(self):
        sh = core.Shelf([shelf_row(), shelf_row("B0BBBBBBBB", need=9000, sell=30000)])
        e, _ = sh.find("", "WH-1000XM4", 9000)
        self.assertEqual(e["asin"], "B0BBBBBBBB")

    def test_same_model_same_numbers_uses_numbers_without_asin(self):
        sh = core.Shelf([shelf_row(), shelf_row("B0BBBBBBBB")])
        e, cand = sh.find("", "WH-1000XM4")
        self.assertEqual((e["asin"], e["need"], e["sell"]), ("", 14000, 25000))
        self.assertEqual(len(cand), 2)

    def test_hit_asin_never_falls_back_to_model(self):
        sh = core.Shelf(SHELF)
        e, cand = sh.find("B0ZZZZZZZZ", "WH-1000XM4")
        self.assertIsNone(e)
        self.assertEqual(cand, ["B0ZZZZZZZZ"])

    def test_full_width_and_space(self):
        sh = core.Shelf([shelf_row(model="PI7 S2")])
        e, _ = sh.find("", "ｐｉ７ｓ２")
        self.assertIsNotNone(e)

    def test_model_with_separators(self):
        sh = core.Shelf([shelf_row(model="WH-1000XM4/B"),
                         shelf_row("B0BBBBBBBB", model="ABC-100／DEF-200"),
                         shelf_row("B0CCCCCCCC", model="DEF-200")])
        self.assertEqual(sh.find("", "WH-1000XM4/B")[0]["asin"], "B0AAAAAAAA")
        self.assertEqual(sh.find("", "WH-1000XM4")[0]["asin"], "B0AAAAAAAA")
        self.assertEqual(sh.find("", "ABC-100")[0]["asin"], "B0BBBBBBBB")
        # 欄そのままが同じ行を先に取る（分けた1つより）
        self.assertEqual(sh.find("", "DEF-200")[0]["asin"], "B0CCCCCCCC")
        self.assertIsNone(sh.find("", "B")[0])           # 1〜2文字の切れはしでは結ばない

    def test_many_rows_with_same_word_is_fast(self):
        import time
        t = time.time()
        sh = core.Shelf([shelf_row("B0%08d" % n, model="-") for n in range(30000)])
        self.assertLess(time.time() - t, 3.0)
        self.assertEqual(len(sh), 30000)


class TestAggregate(Base):
    def test_repriced_listing_counts_once_with_last_price(self):
        res, _ = self.run_agg([
            hit("2026-12-20 10:00:00", price=12000),
            hit("2026-12-21 10:00:00", price=10000, url="https://jp.mercari.com/item/m1?x=1"),
        ], SHELF)
        i = res["items"][0]
        self.assertEqual(i["asin"], "B0AAAAAAAA")
        self.assertEqual(i["d30"]["rings"], 2)
        self.assertEqual(i["d30"]["listings"], 1)
        self.assertEqual(i["d30"]["avg_price"], 10000)
        self.assertEqual(i["d30"]["avg_profit"], 8500)
        self.assertEqual(i["recent"][0]["rings"], 2)

    def test_window_30_days(self):
        res, _ = self.run_agg([
            hit("2026-11-13 17:00:00", url=urls(1)),   # 41日前
            hit("2026-12-20 10:00:00", url=urls(2)),
        ], SHELF)
        i = res["items"][0]
        self.assertEqual(i["d30"]["listings"], 1)
        self.assertEqual(i["all"]["listings"], 2)
        self.assertEqual(res["meta"]["rings_30"], 1)
        self.assertEqual(res["meta"]["rings_all"], 2)
        # 初めて鳴った日から約40.8日 → 2個 ÷ 40.8 × 30 ≒ 1.5
        self.assertAlmostEqual(i["per_month"], 1.5, places=1)

    def test_rings_before_window_are_not_counted_in_30_days(self):
        # 44日前に鳴った出品が、4日前に値下げでまた鳴った
        res, _ = self.run_agg([
            hit("2026-11-10 10:00:00", price=13000),
            hit("2026-12-20 10:00:00", price=10000),
        ], SHELF)
        i = res["items"][0]
        self.assertEqual(i["d30"]["rings"], 1)
        self.assertEqual(i["d30"]["listings"], 1)
        self.assertEqual(i["all"]["rings"], 2)
        self.assertEqual(res["meta"]["rings_30"], 1)

    def test_per_month_uses_the_models_own_span(self):
        # 記録は9月からあるが、この型番は10日前から鳴り始めた
        rows = [hit("2026-09-07 10:00:00", model="OLD-1", title="OLD-1", url=urls(900))]
        rows += [hit("2026-12-%02d 10:00:00" % d, url=urls(d)) for d in range(14, 24)]
        res, _ = self.run_agg(rows, SHELF)
        i = [x for x in res["items"] if x["model"] == "WH-1000XM4"][0]
        self.assertEqual(i["all"]["listings"], 10)
        self.assertEqual(i["per_month"], 10.0)          # 30日より短い時は30日で割る
        self.assertEqual(i["months"], [{"m": "2026-12", "rings": 10, "new": 10}])

    def test_months(self):
        res, _ = self.run_agg([
            hit("2026-11-20 10:00:00", url=urls(1)),
            hit("2026-12-02 10:00:00", url=urls(1), price=9000),    # 同じ出品が12月に値下げ
            hit("2026-12-03 10:00:00", url=urls(2)),
        ], SHELF)
        self.assertEqual(res["items"][0]["months"], [
            {"m": "2026-11", "rings": 1, "new": 1}, {"m": "2026-12", "rings": 2, "new": 1}])

    def test_good_tier(self):
        rows = [hit("2026-12-%02d 10:00:00" % d, price=10000, url=urls(d)) for d in (18, 19, 20)]
        res, _ = self.run_agg(rows, SHELF)
        i = res["items"][0]
        self.assertEqual(i["tier"], "◎")
        self.assertEqual(i["d30"]["ok"], 3)
        self.assertEqual(i["d30"]["med_profit"], 8500)
        self.assertEqual(i["d30"]["score"], 25500)
        self.assertEqual(res["meta"]["good"], 1)

    def test_maybe_tier_when_few(self):
        res, _ = self.run_agg([hit("2026-12-20 10:00:00")], SHELF)
        self.assertEqual(res["items"][0]["tier"], "○")

    def test_thin_profit_is_dash(self):
        # 14,000 + 4,500 − 18,000 = 500
        res, _ = self.run_agg([hit("2026-12-20 10:00:00", price=18000)], SHELF)
        i = res["items"][0]
        self.assertEqual(i["d30"]["avg_profit"], 500)
        self.assertEqual(i["tier"], "－")

    def test_score_is_median_times_count(self):
        # 利益 8,500・7,500・1個だけ飛びぬけた 13,500 → 真ん中 8,500 × 3
        rows = [hit("2026-12-18 10:00:00", price=10000, url=urls(1)),
                hit("2026-12-19 10:00:00", price=11000, url=urls(2)),
                hit("2026-12-20 10:00:00", price=5000, url=urls(3))]
        res, _ = self.run_agg(rows, SHELF)
        s = res["items"][0]["d30"]
        self.assertEqual((s["med_profit"], s["score"], s["max_profit"]), (8500, 25500, 13500))

    def test_score_never_negative(self):
        res, _ = self.run_agg([hit("2026-12-20 10:00:00", price=30000)], SHELF)
        s = res["items"][0]["d30"]
        self.assertEqual((s["med_profit"], s["score"]), (-11500, 0))

    def test_too_cheap_listings_are_left_out(self):
        # 型番は題名にあるが、イヤーパッドや箱だけ（仕入目標の35%より安い）
        rows = [hit("2026-12-%02d 10:00:00" % d, price=p, url=urls(d),
                    title="WH-1000XM4 イヤーパッド")
                for d, p in ((18, 300), (19, 500), (20, 800))]
        res, _ = self.run_agg(rows, SHELF)
        i = res["items"][0]
        self.assertEqual(i["d30"]["cheap"], 3)
        self.assertEqual(i["d30"]["profit_n"], 0)
        self.assertEqual(i["tier"], "△")
        self.assertTrue(i["recent"][0]["cheap"])

    def test_no_numbers_at_all_is_unknown(self):
        res, _ = self.run_agg([hit("2026-12-20 10:00:00", target="")])
        i = res["items"][0]
        self.assertEqual(i["tier"], "△")
        self.assertEqual(i["asin"], "")
        self.assertIsNone(i["d30"]["avg_profit"])
        self.assertEqual(i["key"], "kw:WH-1000XM4")

    def test_lower_bound_when_sell_is_unknown(self):
        # 控えと結べなくても、通知の行に仕入目標があれば「少なくとも」の額は出る
        # 14,000 + 2,000 − 10,000
        res, _ = self.run_agg([hit("2026-12-20 10:00:00")])
        i = res["items"][0]
        self.assertEqual(i["d30"]["avg_profit"], 6000)
        self.assertTrue(i["d30"]["lb"])
        self.assertTrue(i["recent"][0]["lb"])
        self.assertEqual(i["tier"], "○")

    def test_ambiguous_model_still_gets_profit(self):
        # 同じ型番が控えに何行もある（色違いなど）
        shelf = [shelf_row("B0%08d" % n, need=14000 + n * 1000, sell=25000 + n * 1000)
                 for n in range(20)]
        rows = [hit("2026-12-%02d 10:00:00" % d, price=10000, target=16000, url=urls(d))
                for d in (18, 19, 20)]
        res, _ = self.run_agg(rows, shelf)
        i = res["items"][0]
        self.assertEqual(i["asin"], "B000000002")            # 仕入目標が同じ行に決まる
        self.assertEqual(i["d30"]["avg_profit"], 16000 + 4860 - 10000)
        self.assertFalse(i["d30"]["lb"])
        self.assertEqual(i["tier"], "◎")

    def test_auction_not_in_profit(self):
        res, _ = self.run_agg([
            hit("2026-12-20 10:00:00", price=1200, auction="1200"),
            hit("2026-12-20 11:00:00", price=10000, url=urls(2)),
        ], SHELF)
        s = res["items"][0]["d30"]
        self.assertEqual(s["listings"], 2)
        self.assertEqual(s["auctions"], 1)
        self.assertEqual(s["avg_price"], 10000)
        self.assertEqual(s["profit_n"], 1)

    def test_mismatch_blocks_good(self):
        rows = [hit("2026-12-%02d 10:00:00" % d, price=10000, title="バイク用 キャリア",
                    url=urls(d)) for d in (18, 19, 20)]
        res, _ = self.run_agg(rows, SHELF)
        i = res["items"][0]
        self.assertEqual(i["mismatch"], 1.0)
        self.assertEqual(i["tier"], "○")

    def test_hyphen_difference_is_same_model(self):
        self.assertTrue(core._has_model("SONY WH1000XM4 美品", "WH-1000XM4"))
        self.assertFalse(core._has_model("SONY WH-1000XM5", "WH-1000XM4"))

    def test_hit_target_wins_over_shelf_need(self):
        # 通知の時の仕入目標（12,000）を使う。控えの 14,000 ではない
        res, _ = self.run_agg([hit("2026-12-20 10:00:00", price=10000, target=12000)], SHELF)
        self.assertEqual(res["items"][0]["d30"]["avg_profit"], 6500)

    def test_profit_column_wins(self):
        head = HEAD + ["見込み利益"]
        res, _ = self.run_agg([hit("2026-12-20 10:00:00") + ["3,210"]], SHELF, head=head)
        self.assertEqual(res["items"][0]["d30"]["avg_profit"], 3210)

    def test_order_good_first_then_score(self):
        shelf = SHELF + [shelf_row("B0CCCCCCCC", model="X-9", need=5000, sell=9000),
                         shelf_row("B0DDDDDDDD", model="Y-7", need=5000, sell=9000)]
        rows = [hit("2026-12-20 09:00:00", model="X-9", price=3000, target=5000,
                    title="X-9", url=urls(100)),
                hit("2026-12-20 09:30:00", model="Y-7", price=2000, target=5000,
                    title="Y-7", url=urls(101))]
        rows += [hit("2026-12-%02d 10:00:00" % d, price=13000, url=urls(d)) for d in (18, 19, 20)]
        res, _ = self.run_agg(rows, shelf)
        self.assertEqual([i["model"] for i in res["items"]], ["WH-1000XM4", "Y-7", "X-9"])
        self.assertEqual([i["no"] for i in res["items"]], [1, 2, 3])
        self.assertEqual([i["tier"] for i in res["items"]], ["◎", "○", "○"])

    def test_empty(self):
        res = core.aggregate([], core.Shelf(), None, NOW)
        self.assertEqual(res["items"], [])
        self.assertEqual(res["meta"]["rings_all"], 0)


class TestCli(Base):
    def setUp(self):
        super().setUp()
        self.logs = os.path.join(self.dir, "logs")
        self.out = os.path.join(self.dir, "out")
        os.makedirs(self.logs)

    def put(self, rows, name="hits.csv", head=HEAD, shelf=SHELF):
        with open(os.path.join(self.logs, name), "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            if head:
                w.writerow(head)
            w.writerows(rows)
        if shelf is not None:
            with open(os.path.join(self.logs, "shelf_cache.json"), "w", encoding="utf-8") as f:
                json.dump(shelf, f, ensure_ascii=False)

    def build(self, *more):
        return quiet(cli.main, ["build", "--logs", self.logs, "--out", self.out,
                                "--now", "2026-12-24 12:00:00"] + list(more))

    def meta(self):
        with open(os.path.join(self.out, "shelf_stats.json"), encoding="utf-8") as f:
            return json.load(f)["meta"]

    def test_build_writes_three_files_and_keeps_logs(self):
        self.put([hit("2026-12-20 10:00:00", title="</script><script>alert(1)</script>",
                      model="=HYPERLINK(\"http://x\")")],
                 shelf=[shelf_row(model="=HYPERLINK(\"http://x\")")])
        before = {n: os.stat(os.path.join(self.logs, n)).st_mtime_ns for n in os.listdir(self.logs)}
        rc, _ = self.build()
        self.assertEqual(rc, 0)
        self.assertEqual(sorted(os.listdir(self.out)),
                         ["index.html", "shelf_stats.csv", "shelf_stats.json"])
        after = {n: os.stat(os.path.join(self.logs, n)).st_mtime_ns for n in os.listdir(self.logs)}
        self.assertEqual(before, after)            # logs は読むだけ
        with open(os.path.join(self.out, "index.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertNotIn("/*DATA*/", html)
        self.assertNotIn("<script>alert(1)", html)  # 題名でページを壊せない
        self.assertNotIn("件", html)
        with open(os.path.join(self.out, "shelf_stats.csv"), encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[0], core.CSV_HEAD)
        self.assertEqual(rows[1][2:4], ["'=HYPERLINK(\"http://x\")", "B0AAAAAAAA"])   # 式として動かない
        self.assertEqual(len(rows[1]), len(core.CSV_HEAD))
        self.assertEqual(self.meta()["items"], 1)

    def test_build_without_hits_fails(self):
        rc, _ = quiet(cli.main, ["build", "--logs", self.dir, "--out", self.out])
        self.assertEqual(rc, 2)

    def test_unreadable_times_do_not_overwrite_the_good_page(self):
        self.put([hit("2026-12-%02d 10:00:00" % d, url=urls(d)) for d in range(10, 20)])
        self.assertEqual(self.build()[0], 0)
        good = self.meta()["rings_all"]
        self.put([hit("令和8年12月%d日" % d, url=urls(d)) for d in range(10, 20)])
        rc, said = self.build()
        self.assertEqual(rc, 2)
        self.assertIn("作りませんでした", said)
        self.assertEqual(self.meta()["rings_all"], good)       # 前のページのまま

    def test_no_shelf_rows_is_refused_unless_allowed(self):
        self.put([hit("2026-12-20 10:00:00", lst="マサト")])
        self.assertEqual(self.build()[0], 2)
        self.assertFalse(os.path.exists(self.out))
        self.assertEqual(self.build("--allow-empty")[0], 0)

    def test_shrinking_record_is_refused_unless_forced(self):
        self.put([hit("2026-12-%02d 10:00:00" % d, url=urls(d)) for d in range(10, 20)])
        self.assertEqual(self.build()[0], 0)
        self.put([hit("2026-12-10 10:00:00", url=urls(10))])
        rc, said = self.build()
        self.assertEqual(rc, 2)
        self.assertIn("半分", said)
        self.assertEqual(self.meta()["rings_all"], 10)
        self.assertEqual(self.build("--force")[0], 0)
        self.assertEqual(self.meta()["rings_all"], 1)

    def test_bad_file_is_shown_on_the_page(self):
        self.put([hit("2026-12-%02d 10:00:00" % d, url=urls(d)) for d in range(10, 20)])
        r = hit("2026-11-01 10:00:00", url=urls(1))
        self.put([r], name="hits_2026-11.csv", head=None, shelf=None)     # 見出しの無い古いファイル
        rc, _ = self.build()
        self.assertEqual(rc, 1)                                           # 作ったが、読めない物があった
        m = self.meta()
        self.assertEqual(m["rings_all"], 10)
        self.assertTrue(any("hits_2026-11.csv" in w for w in m["warnings"]))
        with open(os.path.join(self.out, "index.html"), encoding="utf-8") as f:
            self.assertIn("hits_2026-11.csv", f.read())

    def test_broken_shelf_keeps_the_old_page(self):
        self.put([hit("2026-12-20 10:00:00")])
        self.assertEqual(self.build()[0], 0)
        with open(os.path.join(self.logs, "shelf_cache.json"), "w", encoding="utf-8") as f:
            f.write('[{"asin": "B0AAAAAAAA", "model": "WH-1')          # 書いている途中
        rc, said = self.build()
        self.assertEqual(rc, 2)
        self.assertIn("控え", said)

    def test_shelf_with_nothing_readable_warns(self):
        self.put([hit("2026-12-20 10:00:00")], shelf=[["B0AAAAAAAA", "WH-1000XM4", 14000, 25000]])
        self.assertEqual(self.build()[0], 0)
        self.assertTrue(any("1行も拾えていない" in w for w in self.meta()["warnings"]))

    def test_wrong_columns_file_is_an_error_not_a_crash(self):
        self.put([hit("2026-12-20 10:00:00")])
        p = os.path.join(self.dir, "cols.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"price": "無い名前"}, f, ensure_ascii=False)
        rc, said = self.build("--columns", p)
        self.assertEqual(rc, 2)
        self.assertIn("無い名前", said)

    def test_lone_surrogate_in_shelf_does_not_crash(self):
        self.put([hit("2026-12-20 10:00:00")], shelf=None)
        with open(os.path.join(self.logs, "shelf_cache.json"), "w", encoding="utf-8") as f:
            f.write('[{"asin":"B0AAAAAAAA","model":"WH-1000XM4","need":14000,"sell":25000,'
                    '"maker":"\\ud83d"}]')
        self.assertEqual(self.build()[0], 0)

    def test_inspect_runs(self):
        self.put([hit("2026-12-20 10:00:00")])
        rc, said = quiet(cli.main, ["inspect", "--logs", self.logs])
        self.assertEqual(rc, 0)
        self.assertIn("当てた列", said)
        self.assertFalse(os.path.exists(self.out))


if __name__ == "__main__":
    unittest.main()
