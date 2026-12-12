"""Reconcile the October 2023 rescue reports in an isolated, offline graph."""

from __future__ import annotations

import argparse
from pathlib import Path

from rdflib import Graph
from rdflib.query import ResultRow

CASE = Path(__file__).resolve().parents[1] / "benchmarks" / "datasets" / "quang_nam_2023"


def select(graph: Graph, name: str) -> list[ResultRow]:
    """Execute a scenario query without loading production or synthetic fixtures."""
    return list(graph.query((CASE / f"{name}.rq").read_text(encoding="utf-8")))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", action="store_true", help="Hiện các tài liệu gốc")
    args = parser.parse_args()
    graph = Graph().parse(CASE / "rescue.ttl")
    pairs = select(graph, "pairs")
    hosts = select(graph, "hosts")
    reports = select(graph, "counts")
    totals = {(str(r.key), str(r.metric)): r.value.toPython() for r in reports}
    sources = {str(r.key): str(r.source) for r in reports}

    print("Cứu nạn ngư dân Quảng Nam | 16-22/10/2023 | Giờ Việt Nam")
    for row in pairs:
        print(
            f"{row.time.toPython():%d/%m %H:%M} · {row.lostBoat} gặp nạn ({row.aboard} người)"
            f" · {row.rescueBoat} cứu {row.rescued} người"
        )
    aboard = sum(int(r.aboard) for r in pairs)
    rescued = sum(int(r.rescued) for r in pairs)
    print(f"\nPhân bố trên {len(hosts)} tàu theo thông báo ngày 18/10")
    for row in hosts:
        print(f"  {row.boat} · {row.people} người")
    print(f"Tổng trên bảy tàu ngày 18/10 · {sum(int(r.people) for r in hosts)}")

    print("\nĐối chiếu các báo cáo")
    print(f"17/10 · Trung tâm cứu nạn ghi nhận {totals['mrcc/early', 'survivors']} người sống.")
    for key in ("mrcc/early2", "pctt/crew2"):
        print(
            f"  QNa 90927 TS · {sources[key]} · {totals[key, 'aboard']} người trên tàu,"
            f" {totals[key, 'survivors']} người sống."
        )
    print(f"19/10 · Đợt đầu có {totals['vgp/firstPickup', 'otherPassengers']} người đi cùng.")
    for key in ("vov/interim", "sggp/portReport"):
        first = totals[key, "firstGroup"]
        second = totals[key, "secondGroup"]
        print(f"  Hai đợt đón theo {sources[key]} · {first} + {second} = {first + second} người.")
    for key in ("sggp/portReport", "vgp/portCheck"):
        print(
            f"20/10 · {sources[key]} · {totals[key, 'passengers']} người về bờ"
            f" gồm {totals[key, 'survivors']} người từ hai tàu"
            f" và {totals[key, 'otherPassengers']} người đi cùng."
        )
    print(
        f"22/10 · Trong {aboard} người trên hai tàu có {rescued} người sống,"
        f" {totals['vgp/portCheck', 'deceased']} người tử vong,"
        f" {totals['vtv/endCheck', 'missing']} người còn mất tích."
    )
    if args.sources:
        for source, url in sorted({(str(r.source), str(r.url)) for r in reports}):
            print(f"\n{source}\n{url}")


if __name__ == "__main__":
    main()
