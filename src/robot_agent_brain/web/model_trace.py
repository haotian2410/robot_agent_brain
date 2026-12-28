"""Public counts include the entire user message, not just its last child."""
from collections import Counter


_PUBLIC_FIELDS = (
    "direct_margin", "domain_margin", "direct_candidate", "direct_proposal", "direct_sha256",
    "stage", "status", "request_id", "finish_reason", "http_status",
    "prompt_sha256", "schema_sha256", "skill_md_sha256", "wire_format",
    "catalog_revision", "understanding_domain", "route_error", "guard_status",
    "elapsed_seconds", "completion_tokens", "prompt_tokens", "total_tokens",
)


def task_metrics(calls):
    """Render summaries from actual attempts. No raw outputs or local paths."""
    counts = Counter()
    details = []
    for call in calls:
        counts[call["stage"]] += 1
        row = {k: call[k] for k in _PUBLIC_FIELDS if k in call}
        if "latency_s" in call:
            row.setdefault("elapsed_seconds", call["latency_s"])
        usage = call.get("usage") or {}
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            if key in usage:
                row.setdefault(key, usage[key])
        details.append(row)
    return dict(model_calls=len(details), model_call_details=details,
                model_stage_counts=dict(counts), understanding_calls=counts["task_understanding"],
                vision_calls=counts["vision_grounding"], skill_planning_calls=counts["skill_planning"])
