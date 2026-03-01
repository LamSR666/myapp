#!/usr/bin/env python3
"""查询中国 A 股涨幅前 100 并汇总板块/题材。

数据源: 东方财富公开行情接口 (免费、实时)
- 个股实时行情: push2.eastmoney.com/api/qt/clist/get
- 板块列表/成分: push2.eastmoney.com/api/qt/clist/get

用法:
    python myapp/app.py
    python myapp/app.py --limit 100 --output-dir output
    python myapp/app.py --use-sample   # 无网络时用内置样例验证逻辑
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, Iterable, List
from urllib.parse import urlencode
from urllib.request import urlopen

EASTMONEY_CLIST_API = "https://push2.eastmoney.com/api/qt/clist/get"
COMMON_UT = "fa5fd1943c7b386f172d6893dbfba10b"


@dataclass
class Stock:
    code: str
    name: str
    pct_chg: float
    latest: float
    amount: float


class EastMoneyClient:
    """东方财富接口客户端（仅使用标准库）。"""

    def __init__(self, timeout: int = 12) -> None:
        self.timeout = timeout

    def _get_json(self, params: Dict[str, str]) -> Dict:
        q = dict(params)
        q.setdefault("ut", COMMON_UT)
        q.setdefault("fltt", "2")
        q.setdefault("invt", "2")
        q.setdefault("pn", "1")
        q.setdefault("po", "1")
        q.setdefault("np", "1")
        q.setdefault("fid", "f3")
        q.setdefault("fields", "f12,f14,f2,f3,f6")
        url = f"{EASTMONEY_CLIST_API}?{urlencode(q)}"
        with urlopen(url, timeout=self.timeout) as resp:
            payload = resp.read().decode("utf-8", errors="ignore")
        return json.loads(payload)

    def _fetch_all_pages(self, base_params: Dict[str, str], page_size: int = 200) -> List[Dict]:
        params = dict(base_params)
        params["pz"] = str(page_size)
        first = self._get_json({**params, "pn": "1"})
        data = first.get("data") or {}
        diff = data.get("diff") or []
        total = int(data.get("total") or len(diff) or 0)
        if total <= page_size:
            return diff

        pages = (total + page_size - 1) // page_size
        rows: List[Dict] = list(diff)
        for pn in range(2, pages + 1):
            nxt = self._get_json({**params, "pn": str(pn)})
            part = (nxt.get("data") or {}).get("diff") or []
            if not part:
                break
            rows.extend(part)
            time.sleep(0.03)
        return rows

    def top_gainers(self, limit: int = 100) -> List[Stock]:
        # A 股范围：沪深京主板/创业板/科创板/北交所等
        fs = "m:0+t:6,m:0+t:13,m:0+t:80,m:1+t:2,m:1+t:23"
        data = self._get_json(
            {
                "fs": fs,
                "pz": str(limit),
                "fid": "f3",
                "fields": "f12,f14,f2,f3,f6",
                "po": "1",  # 按涨幅降序
            }
        )
        diff = (data.get("data") or {}).get("diff") or []
        stocks: List[Stock] = []
        for row in diff[:limit]:
            try:
                stocks.append(
                    Stock(
                        code=str(row.get("f12", "")).zfill(6),
                        name=str(row.get("f14", "")),
                        pct_chg=float(row.get("f3") or 0.0),
                        latest=float(row.get("f2") or 0.0),
                        amount=float(row.get("f6") or 0.0),
                    )
                )
            except (TypeError, ValueError):
                continue
        return stocks

    def board_list(self, board_type: str) -> List[Dict]:
        # 东方财富板块类型：t:2 行业板块, t:3 概念板块
        if board_type not in {"industry", "concept"}:
            raise ValueError("board_type must be industry or concept")
        t = "2" if board_type == "industry" else "3"
        fs = f"m:90+t:{t}+f:!50"
        rows = self._fetch_all_pages({"fs": fs, "fields": "f12,f14", "fid": "f3"}, page_size=200)
        return [{"code": str(r.get("f12", "")), "name": str(r.get("f14", ""))} for r in rows if r.get("f12")]

    def board_members(self, board_code: str) -> List[str]:
        fs = f"b:{board_code}+f:!50"
        rows = self._fetch_all_pages({"fs": fs, "fields": "f12", "fid": "f3"}, page_size=500)
        return [str(r.get("f12", "")).zfill(6) for r in rows if r.get("f12")]


def summarize_by_board(
    stocks: List[Stock],
    tags_by_stock: Dict[str, List[str]],
) -> List[Dict]:
    stocks_by_code = {s.code: s for s in stocks}
    total_amount = sum(max(s.amount, 0.0) for s in stocks) or 1.0

    agg = defaultdict(lambda: {"sum_weight": 0.0, "sum_weighted_pct": 0.0, "count": 0, "members": []})
    for code, tags in tags_by_stock.items():
        stock = stocks_by_code.get(code)
        if stock is None or not tags:
            continue
        weight = stock.amount if stock.amount > 0 else 1.0
        for tag in sorted(set(tags)):
            agg[tag]["sum_weight"] += weight
            agg[tag]["sum_weighted_pct"] += stock.pct_chg * weight
            agg[tag]["count"] += 1
            agg[tag]["members"].append(code)

    rows = []
    for tag, v in agg.items():
        sw = v["sum_weight"] or 1.0
        rows.append(
            {
                "board": tag,
                "member_count": v["count"],
                "weighted_avg_pct": v["sum_weighted_pct"] / sw,
                "weight_share_pct": sw / total_amount * 100,
                "members": ",".join(v["members"][:20]),
            }
        )

    rows.sort(key=lambda x: (x["weighted_avg_pct"], x["weight_share_pct"], x["member_count"]), reverse=True)
    return rows


def write_csv(path: str, rows: Iterable[Dict], headers: List[str]) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=headers)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def build_membership(client: EastMoneyClient, stocks: List[Stock], board_type: str) -> Dict[str, List[str]]:
    target_codes = {s.code for s in stocks}
    tags = defaultdict(list)

    boards = client.board_list(board_type)
    for idx, b in enumerate(boards, start=1):
        code = b["code"]
        name = b["name"]
        try:
            members = set(client.board_members(code))
        except Exception:
            continue
        hit = sorted(target_codes & members)
        for sc in hit:
            tags[sc].append(name)

        if idx % 20 == 0:
            print(f"[{board_type}] 已处理 {idx}/{len(boards)} 个板块", file=sys.stderr)
    return tags


def sample_run(limit: int, output_dir: str) -> None:
    # 无网络时的样例，验证统计逻辑可运行
    stocks = [
        Stock("000001", "平安银行", 5.2, 10.5, 12_000_000),
        Stock("600519", "贵州茅台", 4.6, 1700.0, 18_000_000),
        Stock("300750", "宁德时代", 7.1, 220.0, 16_000_000),
        Stock("000858", "五粮液", 3.5, 130.0, 10_000_000),
    ][:limit]
    industry = {
        "000001": ["银行"],
        "600519": ["酿酒行业"],
        "300750": ["电池"],
        "000858": ["酿酒行业"],
    }
    concept = {
        "000001": ["MSCI中国", "融资融券"],
        "600519": ["白酒", "沪股通"],
        "300750": ["锂电池", "新能源车"],
        "000858": ["白酒", "机构重仓"],
    }

    os.makedirs(output_dir, exist_ok=True)
    write_outputs(stocks, industry, concept, output_dir)
    print(f"样例数据已输出到: {output_dir}")


def write_outputs(stocks: List[Stock], industry_tags: Dict[str, List[str]], concept_tags: Dict[str, List[str]], output_dir: str) -> None:
    os.makedirs(output_dir, exist_ok=True)

    top_rows = []
    for i, s in enumerate(stocks, start=1):
        top_rows.append(
            {
                "rank": i,
                "code": s.code,
                "name": s.name,
                "pct_chg": f"{s.pct_chg:.2f}",
                "latest": f"{s.latest:.2f}",
                "amount": f"{s.amount:.0f}",
                "industry_tags": "|".join(industry_tags.get(s.code, [])),
                "concept_tags": "|".join(concept_tags.get(s.code, [])),
            }
        )

    ind_rank = summarize_by_board(stocks, industry_tags)
    cpt_rank = summarize_by_board(stocks, concept_tags)

    write_csv(
        os.path.join(output_dir, "top100_stocks_with_tags.csv"),
        top_rows,
        ["rank", "code", "name", "pct_chg", "latest", "amount", "industry_tags", "concept_tags"],
    )
    write_csv(
        os.path.join(output_dir, "industry_weighted_ranking.csv"),
        ind_rank,
        ["board", "member_count", "weighted_avg_pct", "weight_share_pct", "members"],
    )
    write_csv(
        os.path.join(output_dir, "concept_weighted_ranking.csv"),
        cpt_rank,
        ["board", "member_count", "weighted_avg_pct", "weight_share_pct", "members"],
    )

    print("\n=== 前100涨幅股(前10展示) ===")
    for r in top_rows[:10]:
        print(f"{r['rank']:>3}. {r['code']} {r['name']:<8} 涨幅 {r['pct_chg']:>6}% 行业[{r['industry_tags']}] 题材[{r['concept_tags']}]")

    print("\n=== 行业板块涨幅权重排名(前10) ===")
    for i, r in enumerate(ind_rank[:10], start=1):
        print(f"{i:>2}. {r['board']:<12} 加权涨幅 {r['weighted_avg_pct']:.2f}% 权重占比 {r['weight_share_pct']:.2f}% 样本数 {r['member_count']}")

    print("\n=== 题材概念涨幅权重排名(前10) ===")
    for i, r in enumerate(cpt_rank[:10], start=1):
        print(f"{i:>2}. {r['board']:<16} 加权涨幅 {r['weighted_avg_pct']:.2f}% 权重占比 {r['weight_share_pct']:.2f}% 样本数 {r['member_count']}")

    print(f"\n结果文件已生成到: {output_dir}")


def real_run(limit: int, output_dir: str) -> None:
    client = EastMoneyClient()
    stocks = client.top_gainers(limit=limit)
    if not stocks:
        raise RuntimeError("未获取到涨幅榜数据，请稍后再试")

    print(f"已获取涨幅前 {len(stocks)} 股票，开始匹配行业/题材…", file=sys.stderr)
    industry_tags = build_membership(client, stocks, "industry")
    concept_tags = build_membership(client, stocks, "concept")

    write_outputs(stocks, industry_tags, concept_tags, output_dir)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="查询A股涨幅前100并输出板块/题材加权排名")
    parser.add_argument("--limit", type=int, default=100, help="查询涨幅榜数量（默认100）")
    parser.add_argument("--output-dir", default="output", help="输出目录")
    parser.add_argument("--use-sample", action="store_true", help="使用内置样例数据运行（无网络时可用）")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.limit <= 0:
        print("--limit 必须为正整数", file=sys.stderr)
        return 2

    try:
        if args.use_sample:
            sample_run(args.limit, args.output_dir)
        else:
            real_run(args.limit, args.output_dir)
    except Exception as e:
        print(f"运行失败: {e}", file=sys.stderr)
        print("提示: 当前环境可能无法访问外网接口；可先用 --use-sample 验证逻辑。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
