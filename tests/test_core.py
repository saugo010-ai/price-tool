"""shelf_stats の試験。外へはつながない・本物の記録は読まない。

  python3 -m unittest discover -s tests -v
"""

import csv
import json
import os
import sys
import tempfile
import unittest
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

    def run_agg(self, rows, shelf_entries=(), cfg=None, **kw):
        p = self.write_hits(rows, **kw)
        got, infos = core.read_hits([p], dict(core.DEFAULTS, **(cfg or {})))
        return core.aggregate(got, core.Shelf(shelf_entries), cfg, NOW), infos


SHELF = [{"asin": "B0AAAAAAAA", "model": "WH-1000XM4", "need": 14000, "sell": 25000,
          "rank": "A", "maker": "ソニー", "name": ""}]


class TestSmall(unittest.TestCase):
    def test_to_int(self):
        self.assertEqual(core.to_int("12,800円"), 12800)
        self.assertEqual(core.to_int("¥9800"), 9800)
        self.assertEqual(core.to_int("１２８００"), 12800)
        self.assertEqual(core.to_int("12800.0"), 12800)
        self.assertIsNone(core.to_int(""))
        self.assertIsNone(core.to_int("なし"))

    def test_parse_ts(self):
        want = datetime(2026, 12, 24, 16, 23, 5)
        self.assertEqual(core.parse_ts("2026-12-24 16:23:05"), want)
        self.assertEqual(core.parse_ts("2026/12/24 16:23:05"), want)
        self.assertEqual(core.parse_ts("2026-12-24T16:23:05+09:00"), want)
        self.assertEqual(core.parse_ts("2026-12-24T07:23:05Z"), want)
        self.assertEqual(core.parse_ts("2026-12-24T16:23:05.123456"),
                         want.replace(microsecond=123456))
        self.assertIsNone(core.parse_ts("きのう"))

    def test_url_key(self):
        self.assertEqual(core.url_key("https://jp.mercari.com/item/m1?afid=1#top"),
                         "https://jp.mercari.com/item/m1")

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

    def test_map_header_target_vs_price(self):
        m = core.map_header(["通知時刻", "リスト名", "目標価格", "出品価格", "商品ページ"])
        self.assertEqual(m["target"], 2)
        self.assertEqual(m["price"], 3)
        self.assertEqual(m["ts"], 0)
        self.assertEqual(m["url"], 4)

    def test_map_header_override(self):
        m = core.map_header(["a", "b", "リスト", "c"], override={"price": 1, "ts": "a"})
        self.assertEqual((m["ts"], m["price"], m["list"]), (0, 1, 2))


class TestRead(Base):
    def test_only_shelf_rows(self):
        res, infos = self.run_agg([
            hit("2026-12-20 10:00:00"),
            hit("2026-12-20 11:00:00", lst="マサト", url="https://jp.mercari.com/item/m2"),
            hit("2026-12-20 12:00:00", lst="《商品棚》", url="https://jp.mercari.com/item/m3"),
        ])
        self.assertEqual(infos[0]["rows"], 3)
        self.assertEqual(res["meta"]["rings_all"], 2)

    def test_skip_test_rows_and_bad_time(self):
        res, infos = self.run_agg([
            hit("2026-12-20 10:00:00"),
            hit("2026-12-20 10:05:00", url="https://jp.mercari.com/item/m0000000001"),
            hit("こわれた時刻", url="https://jp.mercari.com/item/m9"),
        ])
        self.assertEqual(res["meta"]["rings_all"], 1)
        self.assertEqual(infos[0]["skipped"], 2)

    def test_cp932_and_bom(self):
        p = self.write_hits([hit("2026-12-20 10:00:00")], name="hits_sjis.csv", encoding="cp932")
        got, _ = core.read_hits([p], core.DEFAULTS)
        self.assertEqual(len(got), 1)
        p = self.write_hits([hit("2026-12-20 10:00:00")], name="hits_bom.csv", encoding="utf-8-sig")
        got, _ = core.read_hits([p], core.DEFAULTS)
        self.assertEqual(len(got), 1)

    def test_no_header_reports_problem(self):
        p = self.write_hits([hit("2026-12-20 10:00:00")], head=None)
        got, infos = core.read_hits([p], core.DEFAULTS)
        self.assertEqual(got, [])
        self.assertIn("見出し", infos[0]["problem"])

    def test_no_header_with_columns(self):
        # 見出しが無い記録は、列を番号で教えれば読める（1行目は見出しとして捨てられる）
        p = self.write_hits([hit("2026-12-20 09:00:00"), hit("2026-12-20 10:00:00")], head=None)
        ov = {"ts": 0, "list": 1, "site": 2, "model": 3, "title": 4, "price": 5,
              "target": 6, "url": 7}
        got, _ = core.read_hits([p], core.DEFAULTS, ov)
        self.assertEqual(len(got), 1)

    def test_same_row_in_two_files_counted_once(self):
        a = self.write_hits([hit("2026-12-20 10:00:00")], name="hits.csv")
        b = self.write_hits([hit("2026-12-20 10:00:00"),
                             hit("2026-12-21 10:00:00", url="https://jp.mercari.com/item/m2")],
                            name="hits_old.csv")
        got, _ = core.read_hits([a, b], core.DEFAULTS)
        self.assertEqual(len(got), 2)

    def test_short_rows_do_not_crash(self):
        p = os.path.join(self.dir, "hits.csv")
        with open(p, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(HEAD)
            w.writerow(["2026-12-20 10:00:00", "商品棚"])
            w.writerow([])
        got, _ = core.read_hits([p], core.DEFAULTS)
        self.assertEqual(len(got), 1)
        self.assertIsNone(got[0]["price"])


class TestShelf(Base):
    def test_json_shapes(self):
        shapes = [
            [{"asin": "B0AAAAAAAA", "model": "X-1", "need": 1000, "sell": 3000}],
            {"rows": [{"ASIN": "B0AAAAAAAA", "型番": "X-1", "必要仕入れ値": "1,000", "想定売値": 3000}]},
            {"B0AAAAAAAA": {"model": "X-1", "need": 1000, "sell": 3000}},
            {"X-1": {"asin": "B0AAAAAAAA", "need": 1000, "sell": 3000}},
            {"made": "2026-12-24", "items": {"x-1": [{"asin": "B0AAAAAAAA", "need": 1000, "sell": 3000}]}},
        ]
        for n, s in enumerate(shapes):
            p = os.path.join(self.dir, "s%d.json" % n)
            with open(p, "w", encoding="utf-8") as f:
                json.dump(s, f, ensure_ascii=False)
            sh = core.Shelf(core.read_shelf_json(p))
            e, cand = sh.find("", "x-1" if n != 4 else "X-1")
            if n == 4:                      # 型番が入れ物の名前にしか無い形は ASIN で引く
                e, cand = sh.find("B0AAAAAAAA", "")
            self.assertIsNotNone(e, "形 %d" % n)
            self.assertEqual((e["asin"], e["need"], e["sell"]), ("B0AAAAAAAA", 1000, 3000), "形 %d" % n)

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

    def test_same_model_two_rows_is_not_joined(self):
        sh = core.Shelf([dict(SHELF[0]), dict(SHELF[0], asin="B0BBBBBBBB")])
        e, cand = sh.find("", "WH-1000XM4")
        self.assertIsNone(e)
        self.assertEqual(sorted(cand), ["B0AAAAAAAA", "B0BBBBBBBB"])

    def test_full_width_and_space(self):
        sh = core.Shelf([dict(SHELF[0], model="PI7 S2")])
        e, _ = sh.find("", "ｐｉ７ｓ２")
        self.assertIsNotNone(e)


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
            hit("2026-11-13 17:00:00", url="https://jp.mercari.com/item/old"),   # 41日前
            hit("2026-12-20 10:00:00", url="https://jp.mercari.com/item/new"),
        ], SHELF)
        i = res["items"][0]
        self.assertEqual(i["d30"]["listings"], 1)
        self.assertEqual(i["all"]["listings"], 2)
        self.assertEqual(res["meta"]["rings_30"], 1)
        self.assertEqual(res["meta"]["rings_all"], 2)
        # 記録は約40.8日 → 2個 ÷ 40.8 × 30 ≒ 1.5
        self.assertAlmostEqual(i["per_month"], 1.5, places=1)

    def test_good_tier(self):
        rows = [hit("2026-12-%02d 10:00:00" % d, price=10000,
                    url="https://jp.mercari.com/item/m%d" % d) for d in (18, 19, 20)]
        res, _ = self.run_agg(rows, SHELF)
        i = res["items"][0]
        self.assertEqual(i["tier"], "◎")
        self.assertEqual(i["d30"]["ok"], 3)
        self.assertEqual(i["d30"]["profit_sum"], 25500)
        self.assertEqual(res["meta"]["good"], 1)

    def test_maybe_tier_when_few(self):
        res, _ = self.run_agg([hit("2026-12-20 10:00:00")], SHELF)
        self.assertEqual(res["items"][0]["tier"], "○")

    def test_thin_profit_is_dash(self):
        # 目標ちょうどで買っても 見込み利益 = max(4,500, 2,500) − 0 … ではなく 14,000+4,500−18,000 = 500
        res, _ = self.run_agg([hit("2026-12-20 10:00:00", price=18000)], SHELF)
        i = res["items"][0]
        self.assertEqual(i["d30"]["avg_profit"], 500)
        self.assertEqual(i["tier"], "－")

    def test_loss_is_not_added_to_sum(self):
        res, _ = self.run_agg([
            hit("2026-12-20 10:00:00", price=30000, url="https://jp.mercari.com/item/a"),
            hit("2026-12-20 11:00:00", price=10000, url="https://jp.mercari.com/item/b"),
        ], SHELF)
        s = res["items"][0]["d30"]
        self.assertEqual(s["profit_sum"], 8500)
        self.assertEqual(s["avg_profit"], round((8500 - 11500) / 2))

    def test_unknown_without_shelf(self):
        res, _ = self.run_agg([hit("2026-12-20 10:00:00")])
        i = res["items"][0]
        self.assertEqual(i["tier"], "△")
        self.assertEqual(i["asin"], "")
        self.assertIsNone(i["d30"]["avg_profit"])
        self.assertEqual(i["key"], "kw:WH-1000XM4")

    def test_auction_not_in_profit(self):
        res, _ = self.run_agg([
            hit("2026-12-20 10:00:00", price=1200, auction="1200"),
            hit("2026-12-20 11:00:00", price=10000, url="https://jp.mercari.com/item/b"),
        ], SHELF)
        s = res["items"][0]["d30"]
        self.assertEqual(s["listings"], 2)
        self.assertEqual(s["auctions"], 1)
        self.assertEqual(s["avg_price"], 10000)
        self.assertEqual(s["profit_n"], 1)

    def test_mismatch_blocks_good(self):
        rows = [hit("2026-12-%02d 10:00:00" % d, price=10000, title="バイク用 キャリア",
                    url="https://jp.mercari.com/item/m%d" % d) for d in (18, 19, 20)]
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

    def test_order_good_first_then_profit(self):
        shelf = SHELF + [{"asin": "B0CCCCCCCC", "model": "X-9", "need": 5000, "sell": 9000,
                          "rank": "", "maker": "", "name": ""}]
        rows = [hit("2026-12-20 09:00:00", model="X-9", price=1000, target=5000,
                    title="X-9", url="https://jp.mercari.com/item/x")]
        rows += [hit("2026-12-%02d 10:00:00" % d, price=13000,
                     url="https://jp.mercari.com/item/m%d" % d) for d in (18, 19, 20)]
        res, _ = self.run_agg(rows, shelf)
        self.assertEqual([i["model"] for i in res["items"]], ["WH-1000XM4", "X-9"])
        self.assertEqual([i["no"] for i in res["items"]], [1, 2])

    def test_empty(self):
        res = core.aggregate([], core.Shelf(), None, NOW)
        self.assertEqual(res["items"], [])
        self.assertEqual(res["meta"]["rings_all"], 0)


class TestCli(Base):
    def test_build_writes_three_files_and_keeps_logs(self):
        logs = os.path.join(self.dir, "logs")
        out = os.path.join(self.dir, "out")
        os.makedirs(logs)
        p = os.path.join(logs, "hits.csv")
        with open(p, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(HEAD)
            w.writerow(hit("2026-12-20 10:00:00", title="</script><script>alert(1)</script>"))
        with open(os.path.join(logs, "shelf_cache.json"), "w", encoding="utf-8") as f:
            json.dump(SHELF, f, ensure_ascii=False)
        before = {n: os.stat(os.path.join(logs, n)).st_mtime_ns for n in os.listdir(logs)}
        rc = cli.main(["build", "--logs", logs, "--out", out, "--now", "2026-12-24 12:00:00"])
        self.assertEqual(rc, 0)
        self.assertEqual(sorted(os.listdir(out)), ["index.html", "shelf_stats.csv", "shelf_stats.json"])
        after = {n: os.stat(os.path.join(logs, n)).st_mtime_ns for n in os.listdir(logs)}
        self.assertEqual(before, after)            # logs は読むだけ
        with open(os.path.join(out, "index.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertNotIn("/*DATA*/", html)
        self.assertNotIn("<script>alert(1)", html)  # 題名でページを壊せない
        self.assertNotIn("件", html)
        with open(os.path.join(out, "shelf_stats.csv"), encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[0], core.CSV_HEAD)
        self.assertEqual(rows[1][2:4], ["WH-1000XM4", "B0AAAAAAAA"])
        self.assertEqual(len(rows[1]), len(core.CSV_HEAD))
        with open(os.path.join(out, "shelf_stats.json"), encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["meta"]["items"], 1)

    def test_build_without_hits_fails(self):
        rc = cli.main(["build", "--logs", self.dir, "--out", os.path.join(self.dir, "o")])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
