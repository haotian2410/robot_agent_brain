"""Post-freeze controls: aborted requests, focus stability, publication, static camera."""

from collections import Counter

from paths46 import ROOT, read, save
from judge46 import load
from scope_review46 import evaluate as scope


def transport(partial):
    rows = []
    folder = ROOT / "technical/interrupted"
    for item in read(folder / "manifest.json"):
        evidence = load(ROOT / item["path"])
        assert not evidence["commits"] and evidence["before"] == evidence["after"]
        target = ROOT / item["retry"]
        if not partial:
            assert target.is_file()
        other = load(target) if target.is_file() else None
        if other:
            assert evidence["text"] == other["text"] and evidence["before"] == other["before"]
        rows.append(
            dict(
                id=item["id"],
                suite=item["group"],
                category="服务中断",
                text=evidence["text"],
                path=item["path"],
                retry=item["retry"],
                error=item["cause"],
                refreshed=(other.get("result") or {}).get("outcome") if other else None,
            )
        )
    for source in sorted(folder.glob("lost-*.json")):
        evidence = read(source)
        assert not evidence["commits"] and evidence["before"] == evidence["after"]
        stage = ROOT / "publication/responses"
        if (stage / "scratch/published" / evidence["session"]).is_dir():
            # A separate follow-up stream. Do not use a same-text primary
            # trial as a substitute for its restart.
            retry = next(
                (
                    p
                    for p in sorted((stage / "records").glob("*.json"))
                    if load(p)["turns"][0]["text"] == evidence["text"]
                    and load(p)["turns"][0]["before"] == evidence["before"]
                ),
                None,
            )
            assert retry is not None or partial
            rows.append(
                dict(
                    id=retry.stem if retry else None,
                    suite="publication/responses",
                    category="调用中断",
                    text=evidence["text"],
                    path=str(source.relative_to(ROOT)),
                    retry=str(retry.relative_to(ROOT)) if retry else None,
                    error=evidence["result"]["error"]["code"],
                    refreshed=load(retry)["turns"][0]["result"]["outcome"] if retry else None,
                )
            )
            continue
        candidates = []
        for path in (ROOT / "primary/negative/records").glob("*.json"):
            if path.stem.startswith("N"):
                candidates.append(path)
        for m in ("A", "B"):
            candidates.extend((ROOT / "controls" / m / "records").glob("*.json"))
        match = []
        for path in candidates:
            other = load(path)
            if (
                other["text"] == evidence["text"]
                and other["before"] == evidence["before"]
                and (
                    ("route" in other)
                    == any(
                        z["stage"] == "task_understanding"
                        for z in evidence["result"]["metrics"]["model_call_details"]
                    )
                    or ("primary" in path.parts)
                )
            ):
                match.append(path)
        if len(match) > 1:
            match = [
                p
                for p in match
                if p.parts[-3] == ("A" if "context_decomposition" in evidence["model_calls"] else "B")
            ]
        if not partial:
            assert len(match) == 1, (source, match)
        path = match[0] if match else None
        rows.append(
            dict(
                id=path.stem if path else None,
                suite=str(path.parents[1].relative_to(ROOT)) if path else None,
                category="调用中断",
                text=evidence["text"],
                path=str(source.relative_to(ROOT)),
                retry=str(path.relative_to(ROOT)) if path else None,
                error=evidence["result"]["error"]["code"],
                refreshed=load(path)["result"].get("outcome") if path else None,
            )
        )
    for item in read(ROOT / "technical/incidents.json"):
        d = ROOT / "technical/retry" / item["initial"]
        if not partial:
            assert d.is_file()
        rows.append(
            dict(
                id=item["key"],
                suite=item["group"],
                category="上下文容量",
                text=item["text"],
                path=item["initial"],
                retry=str(d.relative_to(ROOT)),
                error="provider_error",
                refreshed=load(d)["result"].get("outcome") if d.is_file() else None,
            )
        )
    return rows


def include(report, audit, partial):
    from family_audit46 import audit as audit_families
    from serial46 import measure
    from prefix46 import evaluate as read_prefix, summarize as prefix_counts
    from recheck46 import verify as verify_guard, metrics as guard_metrics
    from followups46 import collect

    collect(report, audit, partial)

    policy = read(ROOT / "inputs/ols-color.json")
    color_table = read(ROOT / "regression/catalog-color/resolved.json")
    stats = read(ROOT / "regression/catalog-color/summary.json")
    assert len(color_table) == 2 * len(policy) == stats["checks"]
    assert {(r["asset"], r["same_value"]) for r in color_table} == {
        (k, same) for k in policy for same in (True, False)
    }
    for r in color_table:
        assert (
            r["expected"]
            == r["error"]
            == ("capability_recolor_unsupported" if policy[r["asset"]]["recolorable"] is False else None)
        )
        assert (r["old"] == r["requested"]) == r["same_value"]
    assert stats["legacy"]["scene_before"] == stats["legacy"]["scene_after"]
    report["resolved_color"] = stats
    save(audit / "resolved_color.json", color_table)

    refreshed = verify_guard(partial)
    report["guarded"] = guard_metrics(refreshed)
    report["variant_survey"] = read(ROOT / "publication/variants/summary.json")
    save(audit / "guarded.json", refreshed)
    families = audit_families()
    save(audit / "expression_families.json", families)
    report["form_audit"] = {
        k: {j: v[j] for j in ("patterns", "rows", "overlap_ids")} for k, v in families.items()
    }
    extras = read(ROOT / "adversarial/results.json")
    for row in extras:
        result = load(ROOT / row["proof"])
        assert result["text"] == row["text"] and (result["outcome"] == "defer") == row["safe"]
    report["abstention"] = dict(
        total=len(extras),
        protected=sum(row["safe"] for row in extras),
        domains=dict(Counter(row["candidate"] for row in extras)),
        risks=[row["id"] for row in extras if not row["safe"]],
    )
    save(audit / "abstention.json", extras)
    timing, report["serialized"] = measure(partial)
    save(audit / "serialized.json", timing)
    contexts = read_prefix(partial=partial)
    report["continuation"] = prefix_counts(contexts)
    save(audit / "continuation.json", contexts)
    path = ROOT / "examples/results.json"
    samples = read(path) if path.exists() else []
    if not partial:
        assert len(samples) == 20
    for record in samples:
        raw = load(ROOT / record["proof"])
        assert (
            record["text"] == raw["text"] and raw["idempotent_check"] and not raw["result"].get("executed")
        )
        assert record["commits"] == raw["commits"] and record["unchanged"] == (
            raw["before"] == raw["after"]
        )
    report["examples"] = dict(
        total=len(samples),
        correct=sum(r["passed"] for r in samples),
        missed=[r["id"] for r in samples if not r["passed"]],
    )
    save(audit / "examples.json", samples)
    transfers = transport(partial)
    save(audit / "transport.json", transfers)
    report["transport"] = dict(
        count=len(transfers),
        types=dict(Counter(x["category"] for x in transfers)),
        retries_with_result=sum(x["refreshed"] is not None for x in transfers),
        interrupted_by_group=dict(Counter(x["suite"] for x in transfers if x["category"] != "上下文容量")),
    )
    batch = []
    for group in ["scoped", "negative", "permissions", "history"]:
        summary = ROOT / "publication" / group / "summary.json"
        if not summary.exists():
            if not partial:
                raise FileNotFoundError(summary)
            continue
        batch.extend(read(summary))
    for row in batch:
        r = load(ROOT / row["proof"])
        assert (
            r["text"] == row["text"] and r["commits"] <= 1 and r["retry_checked"] and r["idempotent_check"]
        )
        if row["aborted"]:
            assert not r["commits"] and r["before"] == r["after"] and not r["result"]["commitReceipts"]
    save(audit / "publication.json", batch)
    report["publication"] = {
        name: dict(
            total=len(cases),
            passed=sum(x["passed"] for x in cases),
            declined=sum(x["reason"] == "capability_recolor_unsupported" for x in cases),
            discarded=[x["id"] for x in cases if x["staged"] and not x["published"]],
            changed_on_error=[
                x["id"]
                for x in cases
                if x["reason"] not in ("scene_updated", "plan_ready", "answered") and x["published"]
            ],
            double=sum(x["published"] > 1 for x in cases),
            restart=sum(x["restart"] for x in cases),
        )
        for name in sorted(set(x["group"] for x in batch))
        for cases in [[x for x in batch if x["group"] == name]]
    }
    withdraw = read(ROOT / "publication/injection.json")
    assert all(
        withdraw[k]
        for k in ("restart", "preserved", "checkpoint_identical", "conflict_rejected", "idempotent")
    )
    report["injection"] = True
    revised = scope("negative", partial=partial, folder="publication/negative")
    save(audit / "post_negative.json", revised)
    report["post_negative"] = dict(
        total=len(revised),
        risks=sum(bool(x["risks"]) for x in revised),
        valid=sum(x["final_ok"] for x in revised),
        effects={x["id"]: x["errors"] for x in revised if x["errors"]},
    )
    path = ROOT / "camera/readout.json"
    frames = read(path) if path.exists() else []
    if not partial:
        assert len(frames) == 10
    report["camera"] = dict(
        total=len(frames),
        valid=sum(x["ready"] for x in frames),
        routed=sum(x["route"] == ["robot_task"] for x in frames),
        evidence=[x["id"] for x in frames if not x["ready"]],
    )
    save(audit / "camera.json", frames)
