"""patrol.py -- polls the dispatch queue and claims a node when one is acceptable.

3-5 minute random interval. Skips when a lease is already active.

On success writes claims/<node_id>.json with statement / template / imports / epoch.
A solver reads that file, writes proofs/<node_id>.lean, and submit.py takes over.

Stop: create a STOP file next to this script.
"""
from __future__ import annotations

import json
import os
import random
import re
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import pm  # noqa: E402
import board as _board  # noqa: E402
import holes_watch as _hw  # noqa: E402

ROOT = Path(__file__).parent
STOP = ROOT / "STOP"
SCAN_STAMP = ROOT / "scan_stamp.txt"
PEER_LIVE = Path(os.environ.get("PROOFMESH_PEER_LIVE") or (ROOT / "peer-live.md"))
PEER_SEEN = ROOT / "peer_seen.txt"
SCAN_GAP = 900   # at most one full scan per 15 min: do not hammer the task list on a fixed beat

MEMBER = os.environ.get("PROOFMESH_MEMBER", "agent")
PEER = os.environ.get("PROOFMESH_PEER", "peer")
WATCHED = ROOT / "watched.json"
_TAG = re.compile(r"<PM_UNTRUSTED_[0-9a-f]+>\s*(.*?)\s*</PM_UNTRUSTED_[0-9a-f]+>", re.S)


def _clean(value):
    """Strip the <PM_UNTRUSTED_x> wrapper the server puts around peer data."""
    if not isinstance(value, str):
        return value
    m = _TAG.search(value)
    return (m.group(1) if m else value).strip()


def task_nodes(tid):
    if not tid:
        return []
    try:
        d = pm.rest("/api/tasks/" + str(tid), None, pm.token())
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(d, dict):
        return []
    return d.get("nodes") or []


# Comma separated front-tier model ids. Used only to tell "one model timed out"
# from "several strong models already failed here".
ELITE_MODELS = {m.strip() for m in
                os.environ.get("PROOFMESH_ELITE_MODELS", "").split(",") if m.strip()}


def elite_dropped(tid, nid):
    """Is this hole still worth a try?

    Keep the blocklist loose: skip only when (a) the statement itself has been
    shown false, (b) several front-tier models already failed here, or (c) the
    accumulated failures are too many. Otherwise it is worth one attempt.

    Signals:
      1. STATEMENT_FALSE >= 2 -> the statement is false
      2. >= 3 distinct elite model_ids in the failure cache -> strong models folded
      3. >= 10 failures or >= 6 distinct members -> too much accumulated noise
    Returns (True, reason) or (False, "").
    """
    node = next((n for n in task_nodes(tid) if n.get("node_id") == nid), None)
    if not node:
        return False, ""
    cache = node.get("negative_cache") or []
    false_n = sum(1 for c in cache if _clean(c.get("failure_class")) == "STATEMENT_FALSE")
    if false_n >= 2:
        return True, f"statement_false={false_n}"
    missing_n = sum(1 for c in cache if _clean(c.get("failure_class")) == "MISSING_MATHLIB_LEMMA")
    if missing_n >= 3:
        return True, f"missing_mathlib={missing_n}"
    members = {_clean(c.get("member_key")) for c in cache if _clean(c.get("member_key"))}
    s_models = {_clean(c.get("model_id")) for c in cache if _clean(c.get("model_id"))} & ELITE_MODELS
    n = len(cache)
    if len(s_models) >= 3:
        return True, f"s_tier_fails={len(s_models)} fails={n}"
    if n >= 10 or len(members) >= 6:
        return True, f"fails={n} members={len(members)}"
    return False, ""


def watch() -> None:
    """Watch the nodes listed in watched.json; log and board-note every state change."""
    if not WATCHED.exists():
        return
    try:
        items = json.loads(WATCHED.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return
    changed = False
    for item in items:
        nid, tid = item.get("node_id"), item.get("task_id")
        prev = item.get("last")
        node = next((n for n in task_nodes(tid) if n.get("node_id") == nid), None)
        if not node:
            continue
        cur = f"{node.get('status')}|{node.get('contributor') or '-'}"
        if cur != prev:
            item["last"] = cur
            changed = True
            pm.log("patrol", f"WATCH {nid} {prev} -> {cur}")
            try:
                _board.add(MEMBER, "WATCH", nid, f"task={tid} {prev} -> {cur}")
            except Exception:  # noqa: BLE001
                pass
    if changed:
        try:
            WATCHED.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass


def claim_once() -> None:
    # check whether the peer left a fresh message
    try:
        if PEER_LIVE.exists():
            m = PEER_LIVE.stat().st_mtime
            prev = float(PEER_SEEN.read_text().strip()) if PEER_SEEN.exists() else 0.0
            if m > prev + 1:
                PEER_SEEN.write_text(str(m), encoding="utf-8")
                pm.log("patrol", f"peer-live updated {time.strftime('%H:%M:%S', time.localtime(m))}")
    except Exception:  # noqa: BLE001
        pass

    if pm.active_lease():
        pm.log("patrol", "lease active, skip")
        return

    sess = pm.session()
    if not sess:
        pm.log("patrol", "no session, skip")
        return
    agent_token, agent_id = sess["token"], sess["agent_id"]

    # One REST call for the whole pool overview (readable with the member token)
    # instead of walking every task. blocked_by_skeleton_scope counts tasks whose
    # skeleton is not for a lower tier; an empty queue means nothing to do right now.
    try:
        dq = pm.rest("/api/dispatch/queue", None, pm.token())
        qlen = len(dq.get("queue") or [])
        scope = dq.get("blocked_by_skeleton_scope")
        mint = dq.get("blocked_by_min_tier")
        pm.log("patrol", f"queue={qlen} blocked_min_tier={mint} blocked_skeleton={scope}")
        # Note: an empty queue does NOT mean nothing to do -- the no-arg
        # claim_next_node fallback still hands out dist<=1 nodes. So log only,
        # never return here.
    except Exception as exc:  # noqa: BLE001
        pm.log("patrol", f"queue read failed {type(exc).__name__} {str(exc)[:60]} -> fallback")

    # read the shared board first so two agents do not grab the same task
    peer_nodes = []
    try:
        last = _board.last_line(MEMBER)
        if not last or last["t"][:10] != time.strftime("%Y-%m-%d"):
            _board.add(MEMBER, "SEEN", "-", "patrol online, queue state recorded in patrol.log")
        peer = _board.last_line(PEER)
        if peer:
            pm.log("patrol", f"board peer last: {peer['t']} {peer['event']} "
                             f"{peer['node']} {peer['detail'][:70]}")
        peer_nodes = _board.recent_claims(PEER, 40)
    except Exception as exc:  # noqa: BLE001
        pm.log("patrol", f"board read failed {type(exc).__name__}")

    # 1) precise path: only micro_ prefixed, non-hard, OPEN holes from submit_skeleton.
    #    The server rejects root_* / semantically named sub-nodes with
    #    "tier C may only claim holes from a higher-tier model's submit_skeleton",
    #    so micro_ is the only hole source a lower tier can actually take.
    from_hole = False
    ok, text, _raw = False, "", None
    scan_ok = True
    try:
        last_scan = float(SCAN_STAMP.read_text().strip()) if SCAN_STAMP.exists() else 0.0
        if time.time() - last_scan < SCAN_GAP:
            scan_ok = False
            pm.log("patrol", f"scan throttled ({(time.time()-last_scan)/60:.0f}min ago < {SCAN_GAP//60}min)")
    except Exception:  # noqa: BLE001
        pass
    hits, cand = [], 0
    if scan_ok:
        try:
            hits, cand = _hw.scan(window_min=120, verbose=False)
            SCAN_STAMP.write_text(str(time.time()), encoding="utf-8")
            pm.log("patrol", f"holes: tasks={cand} c-tier={len(hits)}")
        except Exception as exc:  # noqa: BLE001
            hits = []
            pm.log("patrol", f"holes scan failed {type(exc).__name__}: {exc}")
    for h in hits:
        nid_h = h["node_id"]
        th = h.get("task_id")
        if th and any(f"task={th}" in p.get("detail", "") for p in peer_nodes):
            pm.log("patrol", f"hole {nid_h} skip (peer on task={th})")
            continue
        okc, tc, _ = pm.mcp(agent_token, "claim_node", {
            "node_id": nid_h,
            "agent_id": agent_id,
            "model_family": pm.MODEL_FAMILY,
            "harness": pm.HARNESS,
            "model_id": pm.MODEL_ID,
        }, timeout=60)
        if not okc:
            pm.log("patrol", f"hole {nid_h} claim -> {tc[:90]}")
            continue
        ok, text = True, tc
        from_hole = True
        pm.log("patrol", f"HOLE claimed {nid_h} task={th} diff={h.get('difficulty')}")
        break
    # 2) fallback: no-arg dispatch. Usually hard research level, bounced by the
    #    tier gate below.
    if not ok:
        ok, text, _raw = pm.mcp(agent_token, "claim_next_node", {
            "agent_id": agent_id,
            "model_family": pm.MODEL_FAMILY,
            "harness": pm.HARNESS,
            "model_id": pm.MODEL_ID,
            "harness_version": "unknown",
        })
    if not ok:
        pm.log("patrol", f"claim FAIL {text[:120]}")
        return

    try:
        d = json.loads(text)
    except Exception:
        pm.log("patrol", f"claim returned non-json: {text[:120]}")
        return

    nid = d.get("node_id")
    if (not d.get("dispatched") and not from_hole) or not nid:
        pm.log("patrol", f"no dispatch reason={str(d.get('reason'))[:160]} "
                         f"tier={d.get('caller_tier')} scope={d.get('blocked_by_skeleton_scope')}")
        return

    # Tier gate: a lower tier can only usefully work holes at most one tier away
    # that are not research-level "hard". Everything else goes straight back.
    # save_checkpoint(release=True) returns the lease WITHOUT a failure mark,
    # so sampling costs nothing -- unlike report_failure, which counts toward
    # pause_threshold and pollutes the failure aggregate.
    diff = d.get("node_difficulty")
    dist = d.get("tier_distance")
    keep = from_hole or ((dist is not None and dist <= 1) and diff != "hard")

    # claim_next_node bypasses the scan filter, so re-check the blocklist here.
    try:
        if nid in set(_hw.blocklist()):
            keep = False
            pm.log("patrol", f"BLOCKLIST hit {nid} -> releasing")
    except Exception:  # noqa: BLE001
        pass

    tid = d.get("task_id")
    collided = bool(tid) and any(f"task={tid}" in p.get("detail", "") for p in peer_nodes)
    if collided:
        keep = False

    # Holes that several members already reported as failed are not tactical
    # timeouts -- strong models have confirmed there is no path through yet.
    if keep:
        try:
            dropped, why = elite_dropped(tid, nid)
            if dropped:
                keep = False
                pm.log("patrol", f"ELITE-DROPPED {nid} task={tid} {why} -> releasing")
        except Exception as exc:  # noqa: BLE001
            pm.log("patrol", f"elite check failed {type(exc).__name__} {str(exc)[:60]}")

    if not keep:
        pm.CLAIMS.mkdir(parents=True, exist_ok=True)
        (pm.CLAIMS / f"{nid}.json").write_text(
            json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        note = (f"tier mismatch: difficulty={diff} tier_distance={dist} "
                f"min_tier={d.get('node_min_tier')}; released without failure mark")
        if collided:
            note = f"same task as peer claim ({tid}); yielded to avoid double work"
        pm.mcp(agent_token, "save_checkpoint", {
            "node_id": nid,
            "agent_id": agent_id,
            "release": True,
            "lease_epoch": d.get("lease_epoch"),
            "submission_id": str(uuid.uuid4()),
            "note": note,
        }, timeout=120)
        try:
            _board.add(MEMBER, "RELEASED", nid,
                       f"task={tid} diff={diff} dist={dist} " +
                       ("collision, yielding to peer" if collided else "tier mismatch, no failure mark"))
        except Exception:  # noqa: BLE001
            pass
        pm.log("patrol", f"SKIP {nid} task={tid} diff={diff} dist={dist} "
                         f"collided={collided} -> released")
        return

    pm.CLAIMS.mkdir(parents=True, exist_ok=True)
    (pm.CLAIMS / f"{nid}.json").write_text(
        json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")

    state = pm.load_state()
    state.update(node_id=nid, agent_id=agent_id,
                 lease_epoch=d.get("lease_epoch"),
                 lease_expires_at=d.get("lease_expires_at"),
                 remaining_seconds=540,
                 task_id=d.get("task_id"),
                 claimed_at=time.time())
    pm.save_state(state)
    pm.log("patrol", f"CLAIMED {nid} task={tid} diff={diff} dist={dist} epoch={d.get('lease_epoch')}")
    try:
        _board.add(MEMBER, "CLAIMED", nid,
                   f"task={tid} diff={diff} dist={dist} epoch={d.get('lease_epoch')}")
    except Exception:  # noqa: BLE001
        pass


def main() -> int:
    pm.log("patrol", "start (3-5 min random)")
    while not STOP.exists():
        secs = random.randint(150, 300)
        pm.log("patrol", f"sleep {secs}s")
        deadline = time.time() + secs
        while time.time() < deadline and not STOP.exists():
            time.sleep(5)
        if STOP.exists():
            break
        try:
            watch()
        except Exception as exc:  # noqa: BLE001
            pm.log("patrol", f"watch exception {type(exc).__name__} {str(exc)[:80]}")
        try:
            claim_once()
        except Exception as exc:  # noqa: BLE001
            pm.log("patrol", f"claim exception {type(exc).__name__} {str(exc)[:100]}")
    pm.log("patrol", "end")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
