"""Read-only approvals shared by the phone screen and its polling endpoints."""
import rivia_builder as builder
import rivia_jobs as jobs
import rivia_agent_jobs as agent_jobs


def _trigger_count():
    try:
        import rivia_triggers
        return int(rivia_triggers.pending_suggestions(count_only=True))
    except Exception:  # noqa: BLE001  a trigger problem must never break the feed
        return 0


def _trigger_items():
    try:
        import rivia_triggers
        return list(rivia_triggers.approval_items())
    except Exception:  # noqa: BLE001
        return []


def waiting_count():
    counts = builder.hub_status()
    return (sum(counts[status] for status in builder.WAITING_STATUSES)
            + jobs.pending_suggestions(count_only=True) + agent_jobs.waiting(count_only=True) + _trigger_count())


def screen():
    items = []
    for blueprint in builder.list_requests(statuses=builder.WAITING_STATUSES, limit=None):
        blocked = blueprint["status"] == "needs_jordan"
        problems = blueprint["gate1"].get("problems", [])
        why = " ".join(problems) if blocked else "Both blueprint checks passed."
        # .get(): a row without the marks (older rows) must never break the whole Approvals screen.
        after_outside_text = bool(blueprint.get("after_outside_text", False))
        outside_text_source = blueprint.get("outside_text_source") if after_outside_text else None
        if after_outside_text:
            why = f"Filed after reading outside text ({outside_text_source or 'outside text'}). {why}"
        items.append({
            "kind": "blueprint",
            "id": blueprint["id"],
            "title": blueprint["goal"][:120],
            "why": why[:200],
            "created": blueprint["at"],
            "after_outside_text": after_outside_text,
            "outside_text_source": outside_text_source,
            "approve_effect": ("Shows the outstanding grants and review issues." if blocked else
                               "Claude Code builds it the next time you work with it. Until then it's under Activity."),
        })
    for jid, name, why, created in jobs.pending_suggestions():
        items.append({
            "kind": "goal_suggestion",
            "id": jid,
            "title": name[:120],
            "why": (why or "")[:200],
            "created": created,
            "approve_effect": "Makes the goal eligible to run under its configured limits.",
        })
    items.extend(_trigger_items())
    items.sort(key=lambda item: (item["created"], item["id"]), reverse=True)
    waiting = agent_jobs.waiting()
    return {"ok": True, "items": items, "agent_jobs": waiting, "approvals_waiting": len(items) + len(waiting)}
