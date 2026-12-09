# -*- coding: utf-8 -*-
"""CLAIM-BOARD -- append-only claim log shared by several agents on one box.

Rules (kept in the board header, both sides follow them):
  1. Append only; never edit or delete a historical line.
  2. One line per event, pipe separated:  time | member | event | node_id | detail
     event is one of: CLAIMED / RELEASED / SUBMITTED / VERIFIED / SEEN
  3. Whoever claims, releases or submits must write a line within 10 s.
  4. Each patrol round reads the tail (40 lines by default) and skips any task
     that the peer has freshly CLAIMED.

CLI:
    python board.py add agentA CLAIMED micro_xxx_1 "task=p142 diff=normal dist=1"
    python board.py show 40
    python board.py last agentA
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

BOARD = Path(os.environ.get("CLAIM_BOARD") or Path(__file__).resolve().parent / "CLAIM-BOARD.md")
FMT = "{t} | {m} | {e} | {n} | {d}\n"


def add(member: str, event: str, node: str = "-", detail: str = "") -> str:
    line = FMT.format(t=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                      m=member, e=event, n=node or "-", d=detail)
    with BOARD.open("a", encoding="utf-8") as f:
        f.write(line)
    return line.rstrip()


def tail(n: int = 40) -> str:
    if not BOARD.exists():
        return ""
    lines = BOARD.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-n:])


def _parse(line: str):
    parts = [p.strip() for p in line.split(" | ")]
    if len(parts) < 5:
        return None
    return {"t": parts[0], "member": parts[1].strip("<>"),
            "event": parts[2], "node": parts[3], "detail": parts[4]}


def recent_claims(member: str, within_min: int = 40) -> list[dict]:
    """CLAIMED rows of one member inside the recent window, newest last."""
    if not BOARD.exists():
        return []
    out = []
    cutoff = datetime.now() - timedelta(minutes=within_min)
    for line in BOARD.read_text(encoding="utf-8", errors="replace").splitlines():
        p = _parse(line)
        if not p or p["member"] != member or p["event"] != "CLAIMED":
            continue
        try:
            t = datetime.strptime(p["t"], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if t >= cutoff:
            out.append(p)
    return out


def last_line(member: str) -> dict | None:
    if not BOARD.exists():
        return None
    for line in reversed(BOARD.read_text(encoding="utf-8", errors="replace").splitlines()):
        p = _parse(line)
        if p and p["member"] == member:
            return p
    return None


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "show"
    if cmd == "add":
        print(add(sys.argv[2], sys.argv[3],
                  sys.argv[4] if len(sys.argv) > 4 else "-",
                  sys.argv[5] if len(sys.argv) > 5 else ""))
    elif cmd == "show":
        print(tail(int(sys.argv[2]) if len(sys.argv) > 2 else 40))
    elif cmd == "last":
        print(last_line(sys.argv[2]) if len(sys.argv) > 2 else "")
    else:
        print(__doc__)
