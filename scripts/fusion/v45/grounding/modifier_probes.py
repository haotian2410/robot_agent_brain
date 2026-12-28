"""Independent grammar probes with two sources and a support on the opposite screen side.

No perception calls. Cases have fixed parse-level expectations. These checks
exercise the slot binder only, so are deliberately excluded from the photo rates.
"""

from shared45 import freeze
from stanza_slots import Abstain, _norm

from grounding.slots import GroundedSlots
from grounding.workspace import ROOT


def scenarios():
    for noun, support in [
        ("ruler", "board"),
        ("gasket", "mat"),
        ("key", "desk"),
        ("tape", "carton"),
    ]:
        for idx, (side, opposite) in enumerate(
            [("left", "right"), ("right", "left"), ("front", "rear"), ("rear", "front")]
        ):
            box = (
                [730, 110, 955, 335]
                if side in {"left", "front"}
                else [55, 740, 350, 960]
            )
            ids = [
                (61, noun, [65, 437, 180, 533]),
                (33, noun, [840, 430, 918, 570]),
                (25, support, box),
            ]
            target = "left" if idx % 2 == 0 else "right"
            text = f"Place the {target} {noun} at the {side} edge of the {support}."
            yield text, ids, 61 if target == "left" else 33, 25
            second = [55, 740, 350, 960] if box[0] > 500 else [730, 110, 955, 335]
            yield text, [*ids, (90, support, second)], None, None
            # A true object selector attached to the support must still resolve.
            text = f"Put the {target} {noun} on the {opposite} {support}."
            yield (
                text,
                [*ids, (90, support, second)],
                61 if target == "left" else 33,
                25,
            )


def run():
    engine = GroundedSlots()
    output = []
    for text, objects, source, destination in scenarios():
        rows = [
            {"kind": k, "label": k, "id": i, "bbox_2d": box} for i, k, box in objects
        ]
        engine.configure(True)
        engine.trace = {}
        p = _norm(text)
        try:
            args = engine._ground("PickAndPlace", p, engine.parse(p), rows, 1)
        except Abstain as ex:
            args = {"reason": str(ex)}
        expected = (
            "ambiguous"
            if source is None
            else "visual"
            if len(rows) == 3
            else "selector"
        )
        ok = (
            args.get("reason") == "ambiguous_instance"
            if source is None
            else args.get("s") == source
            and args.get("d") == destination
            and args["m"] == ("visual" if expected == "visual" else "relation")
        )
        output.append(
            {
                "text": text,
                "objects": rows,
                "source": source,
                "target": destination,
                "scope": expected,
                "correct": ok,
                "params": args,
                "trace": engine.trace,
            }
        )
    freeze(ROOT / "audit/modifier-confirmation.json", output)
    for k in sorted({a["scope"] for a in output}):
        rows = [r for r in output if r["scope"] == k]
        print(k, len(rows), sum(r["correct"] for r in rows))
        for r in rows:
            if not r["correct"]:
                print(r["text"], r["params"])


if __name__ == "__main__":
    run()
