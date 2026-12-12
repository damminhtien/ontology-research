"""Replay the fictional TS-17 drinking water handovers using only local RDF."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path

from rdflib import XSD, Graph, Literal
from rdflib.query import ResultRow

CASE = Path(__file__).resolve().parents[1] / "benchmarks" / "datasets" / "truong_sa"
SHIFTS = ("10:00", "13:40", "14:05")


def cutoff_at(clock: str) -> Literal:
    """Map local shift time to the scenario day, with an explicit UTC offset."""
    try:
        instant = datetime.strptime(f"2025-09-18 {clock} +0700", "%Y-%m-%d %H:%M %z")
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Nhập giờ theo dạng HH:MM") from exc
    return Literal(instant, datatype=XSD.dateTime)


def select(graph: Graph, name: str, cutoff: Literal) -> list[ResultRow]:
    """Bind the same local cutoff for all scenario queries."""
    query = (CASE / f"{name}.rq").read_text(encoding="utf-8")
    return list(graph.query(query, initBindings={"cutoff": cutoff}))


def snapshot(graph: Graph, cutoff: Literal) -> tuple[list[ResultRow], list[ResultRow]]:
    """Return the handover ledger and the independent radio candidate list."""
    return select(graph, "deliveries", cutoff), select(graph, "candidates", cutoff)


def print_evidence(graph: Graph, cutoff: Literal) -> None:
    """Show arrival order separately from observation time."""
    print("\nGiờ nhận | Giờ ghi nhận tại nguồn | Nguồn | Mã bản ghi | Chi tiết")
    for row in select(graph, "evidence", cutoff):
        received = row.available.toPython().strftime("%d/%m %H:%M")
        seen = row.observed.toPython().strftime("%d/%m %H:%M") if row.observed else "—"
        print(f"{received} | {seen} | {row.source} | {row.key} | {row.note or ''}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--at", type=cutoff_at, metavar="HH:MM", help="Giờ địa phương ngày 18/09")
    parser.add_argument("--evidence", action="store_true", help="In nhật ký nhận hồ sơ")
    args = parser.parse_args()
    graph = Graph().parse(CASE / "water_delivery.ttl")
    print("TS-17 | Ngoài khơi đảo Trường Sa | Mô phỏng ngày 18/09/2025 (UTC+7)")
    if args.evidence:
        print_evidence(graph, args.at or cutoff_at(SHIFTS[-1]))
    cutoffs = [args.at] if args.at else map(cutoff_at, SHIFTS)
    for cutoff in cutoffs:
        print(f"\n{cutoff.toPython():%H:%M}")
        rows, candidates = snapshot(graph, cutoff)
        if not rows:
            print("Chưa nhận được dòng nào từ sổ giao.")
            continue
        confirmed = 0
        litres = 0
        for row in rows:
            print(f"{row.lot} · {row.senderTeam} ({row.sender}) · {row.cans} can")
            if str(row.status) == "unmatched":
                print("  Chưa đối chiếu được phiếu nhận.")
                for entry in candidates:
                    if entry.lot == row.lot:
                        print(
                            f"  {entry.heard} · {entry.code} ({entry.team}), sổ ghi {entry.entered}"
                        )
                continue
            if str(row.status) == "corroborated":
                confirmed += int(row.cans)
                litres += int(row.litres)
                status = "đã duyệt"
            else:
                status = "chờ duyệt"
            print(f"  Phiếu {row.receipt} · {row.team} ({row.recipient}) · {status}")
        total = sum(int(row.cans) for row in rows)
        print(f"Đã duyệt {confirmed}/{total} can trong sổ giao, tương ứng {litres} lít.")


if __name__ == "__main__":
    main()
