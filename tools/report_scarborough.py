"""Review public evidence for the February 2024 Scarborough incident offline."""

from __future__ import annotations

import argparse
from itertools import groupby
from pathlib import Path

from rdflib import Graph
from rdflib.query import ResultRow

CASE = Path(__file__).resolve().parents[1] / "benchmarks" / "datasets" / "scarborough_2024"
STATUS = {
    "corroborated": "Có đối chứng",
    "review_required": "Cần đối chiếu",
    "rejected": "Loại khỏi bằng chứng",
}


def select(graph: Graph, name: str) -> list[ResultRow]:
    """Run a query against the isolated incident graph."""
    return list(graph.query((CASE / f"{name}.rq").read_text(encoding="utf-8")))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", action="store_true", help="Hiện căn cứ cho từng nhận định")
    args = parser.parse_args()
    graph = Graph().parse(CASE / "incident.ttl")
    evidence = select(graph, "evidence")
    print("Scarborough · Philippines và Trung Quốc · tháng 2/2024")
    print(f"{len({row.source for row in evidence})} nguồn. Một số bản tin dẫn cùng một phát ngôn.")
    reports = [row for row in evidence if str(row.role) == "reported_time"]
    for row in sorted(reports, key=lambda row: row.time):
        print(f"{row.time.toPython():%d/%m %H:%M} (UTC+8) · {row.description}")
    for trip in select(graph, "supplies"):
        litres = f"{int(trip.litres):,}".replace(",", ".")
        print(
            f"{trip.name} · {trip.boats} tàu cá · {litres} lít dầu"
            f" · {trip.reports} bản tin dẫn BFAR"
        )

    for _, rows in groupby(evidence, key=lambda row: row.review):
        records = list(rows)
        first = records[0]
        print(f"\n{first.question} [{STATUS[str(first.status)]}]")
        print(first.finding)
        if args.sources:
            for row in records:
                origin = f" · {row.origin}" if row.origin else ""
                issued = f"{row.issued} · " if row.issued else ""
                print(f"  {issued}{row.publisher}{origin} · {row.description}\n  {row.url}")


if __name__ == "__main__":
    main()
