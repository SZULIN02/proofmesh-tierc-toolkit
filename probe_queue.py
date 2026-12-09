"""Probe: one read-only GET of /api/dispatch/queue.

Prints the top-level keys, the number of queued nodes, and the per-item fields
that decide whether a lower tier can take anything: difficulty, tier_distance,
min_tier and claimed_by.
"""
import json

import pm

d = pm.rest("/api/dispatch/queue", None, pm.token())
if isinstance(d, dict):
    print("TOPKEYS", list(d.keys()))
    items = d.get("items") or d.get("queue") or d.get("nodes") or []
else:
    items = d or []
print("COUNT", len(items))
for it in items[:20]:
    keys = {k: it.get(k) for k in ("task_id", "node_id", "difficulty", "node_difficulty",
                                   "tier_distance", "min_tier", "caller_tier", "status",
                                   "claimed_by", "model_id") if k in it}
    print(json.dumps(keys, ensure_ascii=False))
