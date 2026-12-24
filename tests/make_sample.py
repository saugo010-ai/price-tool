"""見本のデータ（全部作り物）を作る。本物の記録は入っていない。

  python3 tests/make_sample.py <出す先のフォルダ>

出す物: hits.csv・shelf_cache.json（爆速通知の logs フォルダの代わり）
"""

import csv
import json
import os
import random
import sys
from datetime import datetime, timedelta

NOW = datetime(2026, 12, 24, 17, 0)

# 型番・メーカー・ランク・仕入目標・想定売値・月の出方・値段のぶれ
ITEMS = [
    ("WH-1000XM4", "ソニー", "A", 14500, 24800, 14, 0.80),
    ("DSC-WX350", "ソニー", "B", 9800, 17800, 9, 0.85),
    ("EH-NA0J", "パナソニック", "A", 11200, 19800, 7, 0.88),
    ("TD-M1", "ティアック", "C", 21000, 36800, 3, 0.92),
    ("RC-S380", "ソニー", "B", 1300, 4200, 22, 0.95),
    ("MDR-M1ST", "ソニー", "A", 16800, 27500, 6, 0.97),
    ("KTOFG124", "壽屋", "S", 7200, 13800, 2, 0.90),
    ("ATV-SG1", "オーディオテクニカ", "C", 5400, 10800, 5, 1.02),
    ("CT-X700", "カシオ", "B", 8900, 16500, 8, 0.99),
    ("PI7 S2", "Bowers & Wilkins", "N", 19800, 33800, 1, 0.86),
]
WRONG = ["CT-X700"]          # 別の商品に当たりやすい型番（題名に型番が出ない）
NO_SHELF = ["ATV-SG1"]       # 控えに同じ型番が2行ある＝結べない


def main(out):
    rnd = random.Random(20261224)
    os.makedirs(out, exist_ok=True)
    rows = []
    n = 0
    for model, maker, rank, need, sell, per_month, drift in ITEMS:
        days = 41                               # 11/13 から鳴り始めた形
        count = max(1, round(per_month * days / 30))
        for _ in range(count):
            n += 1
            ts = NOW - timedelta(minutes=rnd.randint(30, days * 1440))
            price = int(round(need * rnd.uniform(drift - 0.22, min(1.0, drift + 0.05)), -2))
            site = rnd.choice(["mercari", "mercari", "flea"])
            if site == "mercari":
                url = "https://jp.mercari.com/item/m%011d" % (90000000000 + n)
            else:
                url = "https://paypayfleamarket.yahoo.co.jp/item/z%09d" % n
            if model in WRONG and rnd.random() < 0.7:
                title = "バイク用 リアキャリア 中古 送料込み"
            else:
                title = "%s %s 中古 動作確認済み" % (maker, model)
            auction = "1200" if rnd.random() < 0.04 else ""
            urgent = "1" if price <= need * 0.75 else ""
            rows.append([ts, "商品棚", site, model, title, price, need, url, urgent, auction])
            if rnd.random() < 0.25:             # 値下げでもう一度鳴る
                ts2 = ts + timedelta(hours=rnd.randint(2, 40))
                if ts2 < NOW:
                    rows.append([ts2, "商品棚", site, model, title,
                                 price - rnd.choice([300, 500, 1000]), need, url, urgent, auction])
        # ほかのリストの行（数えない物）
        rows.append([NOW - timedelta(days=rnd.randint(1, 30)), "マサト", "mercari", model,
                     "%s %s" % (maker, model), need - 500, need,
                     "https://jp.mercari.com/item/m%011d" % (80000000000 + n), "", ""])
    rows.sort(key=lambda r: r[0])
    with open(os.path.join(out, "hits.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["時刻", "リスト", "サイト", "型番", "タイトル", "価格", "仕入目標", "URL",
                    "緊急", "オークション"])
        for r in rows:
            w.writerow([r[0].strftime("%Y-%m-%d %H:%M:%S")] + r[1:])
    shelf = []
    for k, (model, maker, rank, need, sell, _pm, _d) in enumerate(ITEMS):
        e = {"asin": "B0SAMPLE%02d" % k, "model": model, "maker": maker, "rank": rank,
             "need": need, "sell": sell}
        shelf.append(e)
        if model in NO_SHELF:
            shelf.append(dict(e, asin="B0SAMPLEX%d" % k))
    with open(os.path.join(out, "shelf_cache.json"), "w", encoding="utf-8") as f:
        json.dump({"rows": shelf}, f, ensure_ascii=False)


if __name__ == "__main__":
    main(sys.argv[1])
