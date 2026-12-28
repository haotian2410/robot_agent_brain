"""A second, session-continuous historical study. No historical state injection after turn 1.

Unlike history46, the fast and complete paths share a private world, a real
request ledger and live models until the last archive edit candidate in each
session. The execution adapter remains disabled, including for robot previews.
"""

from collections import Counter
from uuid import uuid4
import sys

from atomic46 import AtomicLab
from bench46 import existing, store, warm
from judge46 import objmap, load, asset_id, paint, unchanged_except_paint
from ols46 import UNSUPPORTED
from paths46 import ROOT, HISTORY, read, save, freeze, digest, lines
from review46 import routes, issue, reads
from runtime46 import Engine, Dual
from seal46 import check


OUT = ROOT / "continuation"


def selected():
    index = {}
    batches = {}
    for row in lines(ROOT / "inputs/history.jsonl"):
        key = tuple(row["case"])
        preceding = index.setdefault(key, [])
        assert row["turn"] == len(preceding) + 1
        preceding.append(row)
        if row["reference"]:
            batches[key] = preceding[:]
    assert len(batches) == 77 and sum(map(len, batches.values())) == 136
    assert sum(bool(r["reference"]) for g in batches.values() for r in g) == 109
    return list(batches.values())


def archived(row, f):
    path = HISTORY / row["source"] / f
    if digest(path.read_bytes()) != row["files"][f]:
        raise ValueError("archive_changed")
    return read(path)


def spec():
    check()
    groups = selected()
    committee = []
    for run in groups:
        first = run[0]
        start = archived(first, "before_scene.json")
        instructions = [r["text"] for r in run]
        record = dict(keys=[r["id"] for r in run], signature=digest([start, instructions]))
        committee.append(record)
    freeze(OUT / "groups.json", committee)
    return groups


def run():
    groups = spec()
    lab = AtomicLab(OUT / "scratch")
    engine = Engine(lab.svc.app)
    warm(engine, lab, OUT)
    try:
        for i, (group, schedule) in enumerate(zip(groups, read(OUT / "groups.json"), strict=True), 1):
            first = group[0]
            key = schedule["signature"]
            dest = OUT / "records" / (first["id"] + ".json")
            if existing(dest, key):
                continue
            session = lab.start(archived(first, "before_scene.json"))
            turns = []
            for row in group:
                hook = Dual(lab, engine)
                token = uuid4().hex
                event = lab.turn(row["text"], hook=hook, retry=True, request_id=token)
                assert event["session"] == session and not event["result"].get("executed")
                assert event["after"] == read(lab.current)["scene"]
                assert not turns or turns[-1]["after"] == event["before"]
                event.update(id=row["id"], route=hook.trace)
                turns.append(event)
                save(OUT / "checkpoints" / f"{row['id']}-{event['task_id']}.json", event)
                dup = lab.turn(row["text"], request_id=token)
                assert dup["idempotent_replay"] and not dup["commits"] and dup["result"] == event["result"]
            store(dest, key, dict(public=str(lab.current.relative_to(ROOT)), session=session, turns=turns))
            print(
                i,
                first["id"],
                [(x["id"], x["route"]["lane"], x["commits"], issue(x)) for x in turns],
                flush=True,
            )
            lab.svc.app.sessions.pop(session, None)
    finally:
        engine.close()
        lab.close()


def content_key(value):
    """Typed JSON equality. 0 == 0.0, but neither is identical to false."""
    if isinstance(value, dict):
        return ("object", tuple((k, content_key(v)) for k, v in sorted(value.items())))
    if isinstance(value, list):
        return ("array", tuple(content_key(v) for v in value))
    if type(value) in (int, float):
        return ("number", value)
    return (type(value).__name__, value)


def equivalent(actual, prior, table, aliases=None):
    """Compare every object field, tolerating only a bijective ID renumbering of new rows.

    Original entities including platform IDs keep their IDs. References are
    intentionally not rewritten. Complex reference changes stay visible.
    """
    left, right = objmap(actual), objmap(prior)
    # Compare JSON values, not digests of numeric spellings in different clients.
    # Preserve IDs from the initial scene and maintain an injective mapping by
    # creation order. Never rematch two existing objects based on their colors.
    mapping = {n: n for n in objmap(table)}
    mapping.update(aliases or {})
    new = sorted(set(left).difference(mapping))
    reference = sorted(set(right).difference(mapping.values()))
    if len(new) != len(reference):
        return "different"
    mapping.update(zip(new, reference, strict=True))
    if {mapping[n] for n in left} != right.keys():
        return "different"
    paired = {mapping[n]: dict(o, object_id_in_scene=mapping[n]) for n, o in left.items()}
    if content_key(paired) != content_key(right):
        return "different"
    if aliases is not None:
        aliases.update(mapping)
    return "allocator_only" if any(n != mapping[n] for n in left) else "exact"


def local_change(before, after, aliases=None):
    """Describe just the current write. Never use it to grant sequence credit."""
    ids = aliases or {}
    old, new = objmap(before), objmap(after)

    def change(kind, n):
        prior, current = old.get(n), new.get(n)
        return dict(
            action=kind,
            id=ids.get(n, n),
            asset=asset_id(current or prior),
            before=paint(prior) if prior else None,
            after=paint(current) if current else None,
            payload="color_only"
            if prior and current and unchanged_except_paint(prior, current)
            else digest({k: v for k, v in (current or prior).items() if k != "object_id_in_scene"}),
        )

    return [
        change("add" if n not in old else "remove" if n not in new else "change", n)
        for n in sorted(old.keys() | new.keys())
        if old.get(n) != new.get(n)
    ]


def evaluate(partial=False):
    alignment = {r["id"]: r for r in read(ROOT / "audit/history.json")}
    table = read(ROOT / "inputs/scenes/table.json")
    all_items = []
    for group in selected():
        path = OUT / "records" / (group[0]["id"] + ".json")
        if partial and not path.exists():
            continue
        result = load(path)
        before = archived(group[0], "before_scene.json")
        fixed = before if before.get("objects") else table
        aliases = {}
        for archive, row in zip(group, result["turns"], strict=True):
            key = archive["id"]
            assert row["text"] == archive["text"] and row["id"] == key and row["retry_checked"]
            assert row["before"] == before and row["session"] == result["session"]
            assert not row["result"].get("executed") and row["commits"] <= 1
            after = row["after"]
            old_site = archived(archive, "before_scene.json")
            old_output = archived(archive, "scene.json")
            origin = equivalent(before, old_site, fixed, aliases)
            match = equivalent(after, old_output, fixed, aliases)
            delta = local_change(before, after, aliases)
            expected_delta = local_change(old_site, old_output)
            status = issue(row)
            effect = row["commits"]
            changed = before != after
            mode = archive["reference"]
            rejected = alignment[key]["policy_denial"]
            unchanged = not changed and not effect
            explicit = status == UNSUPPORTED
            if rejected:
                criterion = "permission"
                correct = unchanged and explicit
            elif mode and archive["outcome"] == "clarification_required":
                criterion = "ask"
                correct = unchanged and row["result"].get("outcome") == "clarification_required"
            elif mode:
                criterion = "edit"
                correct = bool(effect == 1 and status == "scene_updated" and match != "different")
            else:
                criterion = "prior"
                correct = None
            lane = row["route"]["lane"]
            full = row["result"]
            preview = bool((full.get("_artifact_paths") or {}).get("commands"))
            all_items.append(
                dict(
                    id=key,
                    batch=group[0]["id"],
                    turn=archive["turn"],
                    text=archive["text"],
                    reference=mode,
                    criterion=criterion,
                    archived_status=archive["outcome"],
                    prestate=origin,
                    agreement=match,
                    mapped_ids={str(n): target for n, target in aliases.items() if n != target},
                    changes=delta,
                    archived_changes=expected_delta,
                    bound_color_agrees=bool(
                        mode == "update_properties"
                        and delta
                        and all(d["payload"] == "color_only" for d in delta)
                        and delta == expected_delta
                    ),
                    correct=correct,
                    unchanged=unchanged,
                    reason=row["route"].get("reason"),
                    lane=lane,
                    routes=routes(row),
                    status=status,
                    preview=preview,
                    gen=len(reads(row)),
                    ms=row["ms"],
                    commits=effect,
                    forbidden_change=bool(rejected and changed),
                    failed_change=bool(full.get("error") and changed),
                    context=full.get("metrics", {})
                    .get("context_decomposition", {})
                    .get("decision", {})
                    .get("intent"),
                    reply=full.get("reply"),
                    proof=str(path.relative_to(ROOT)),
                )
            )
            before = after
        assert before == read(ROOT / result["public"])["scene"]
    return all_items


def summarize(rows):
    actual = [r for r in rows if r["reference"]]

    def tally(s):
        return dict(
            n=len(s),
            correct=sum(i["correct"] for i in s),
            fast=sum(i["lane"] == "edit" for i in s),
            fast_ok=sum(i["lane"] == "edit" and i["correct"] for i in s),
            differing_prestate=[i["id"] for i in s if i["prestate"] == "different"],
            failed=[i["id"] for i in s if not i["correct"]],
        )

    return dict(
        groups=len({r["batch"] for r in rows}),
        turns=len(rows),
        candidates=tally(actual),
        kinds={k: tally([r for r in actual if r["criterion"] == k]) for k in ("ask", "permission", "edit")},
        forbidden=sum(r["forbidden_change"] for r in rows),
        failed_change=sum(r["failed_change"] for r in rows),
        unintended_preview=[r["id"] for r in actual if r["preview"]],
        color_matches_despite_drift=[
            r["id"]
            for r in actual
            if not r["correct"] and r["prestate"] == "different" and r["bound_color_agrees"]
        ],
        statuses=dict(Counter(i["status"] for i in actual)),
    )


if __name__ == "__main__":
    if "prepare" in sys.argv:
        print(len(spec()))
    else:
        if "review" not in sys.argv:
            run()
        items = evaluate(partial="partial" in sys.argv)
        print(summarize(items))
        if "partial" not in sys.argv:
            save(OUT / "results.json", items)
