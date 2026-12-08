# -*- coding: utf-8 -*-
"""一次性写入 A12 主播稿演示 SKU：产品主档、9 条资料、六段循环稿。"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ctl import store  # noqa: E402

SKU = "A12"
NAME = "A12 电动骑行行李箱（主播稿·待核验）"
ALIASES = ["A12款", "骑行箱"]
SRC = "【测试】主播口播稿 2026-12-03：A12 参数，待商品页/铭牌核验"
VALID_FROM = "2026-12-03"
VALID_TO = "2026-12-31"

FACTS = [
    ("weight", "9", "kg", "含电池", "A12 整机净重 9 kg（含电池）"),
    ("size", "38 × 23.5 × 58", "cm", "箱体外部尺寸", "A12 箱体 38 × 23.5 × 58 cm"),
    ("battery", "93.6", "Wh", "36V 电池", "A12 电池 36V、93.6 Wh"),
    ("detach", "可以", "", "按说明书拆装", "A12 电池可以拆下，拆装前先关机"),
    ("charging", "2.5", "小时", "使用原装充电器", "A12 满电约 2 到 3 小时"),
    ("range", "8–15", "公里", "标称续航，视载重与路况", "A12 标称续航 8 到 15 公里"),
    ("load", "120", "kg", "最大承重", "A12 最大承重 120 kg"),
    ("warranty", "整机一年，电池六个月", "", "以商品页为准", "A12 箱体质保一年、电池六个月"),
    ("price", "以商品页为准", "", "直播间专属价", "A12 价格以商品页为准"),
]

SCRIPTS = [
    "刚进来的先别划走。总拖着箱子赶机场、逛景区，走到手酸肩疼的，看这个——能骑的电动行李箱。",
    "它一个顶三样：行李箱、代步车、充电宝。ABS+PC 箱体，28 升，净重 9 公斤，黑灰橙粉四个颜色。",
    "250W 电机，前 5.5 寸后 5 寸静音轮，标称时速 13 公里，续航 8 到 15 公里，最大承重 120 公斤。",
    "36V、93.6Wh 电池，按所乘航司规定携带；满电约 2 到 3 小时，还能给手机应急充电。",
    "TSA 海关锁，内部分层，14、15 寸电脑有专用插袋；机场、高铁站、景区短途，骑着就走。",
    "今天直播间专属价，点关注、亮灯牌，扣“出行”，下单送收纳袋和充电线；颜色库存以购物车为准，拍下 48 小时发，箱体质保一年。想解放双腿的，点下方 1 号链接。",
]


def main():
    store.init()
    store.upsert_product(SKU, NAME, ALIASES, status="test", actor="admin-a12")
    for field, value, unit, condition, quote in FACTS:
        ver = store.set_field(SKU, field, value, unit, condition, quote,
                              speakable=True, valid_from=VALID_FROM,
                              valid_to=VALID_TO, status="approved", actor="admin-a12")
        print(f"fact {field} -> v{ver}")
    items = store.scripts()
    items = [x for x in items if x.get("sku") != SKU]
    items.extend({"sku": SKU, "text": text} for text in SCRIPTS)
    n = store.set_scripts(items, actor="admin-a12")
    store.script_index_set(0)
    print(f"scripts {n}, total facts {len(store.facts(SKU))}")

    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state", "catalog.json")
    data = json.load(open(path, encoding="utf-8"))
    data["revision"] = int(data.get("revision") or 1) + 1
    data["note"] = "A12 为主播稿演示 SKU，参数待商品页/铭牌核验；A09/A11 保持测试数据。"
    data["products"] = [p for p in data["products"] if p["sku"] != SKU]
    data["products"].append({"sku": SKU, "name": NAME, "aliases": ALIASES, "status": "test"})
    data["facts"] = [f for f in data["facts"] if f["sku"] != SKU]
    for field, value, unit, condition, quote in FACTS:
        data["facts"].append({
            "sku": SKU, "field": field, "value": value, "unit": unit,
            "condition": condition, "source_id": "S-TEST-12",
            "source_quote": quote + "。" + SRC,
            "valid_from": VALID_FROM, "valid_to": VALID_TO,
            "speakable": True, "status": "approved",
            "verified_by": "测试", "verified_at": "2026-12-03",
        })
    data["scripts"] = [s for s in data.get("scripts", []) if s.get("sku") != SKU]
    data["scripts"].extend({"sku": SKU, "text": text} for text in SCRIPTS)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    print("catalog.json updated, revision", data["revision"])


if __name__ == "__main__":
    main()