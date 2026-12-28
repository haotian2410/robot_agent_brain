"""Keep the original V4.6 freeze valid. This revision has its own reproducible lock."""

from pathlib import Path
import os
from paths46 import ROOT, C, B, read, freeze, digest, lines
from seal46 import check as prior_check

R2 = ROOT / "round2"
CODE = Path(__file__).resolve().parent
P = Path(os.environ["P"]).resolve()
if P == ROOT or ROOT.name.endswith("history45"):
    raise RuntimeError("use an independent run folder")


def lock():
    prior_check()
    paths = [R2 / "training" / p for p in ("edit.npz", "labels.json", "edit.json")]
    paths.extend([R2 / "holdout.jsonl", R2 / "holdout.json", ROOT / "freeze/manifest.json"])
    paths.extend(
        sorted(set(ROOT / "inputs/scenes" / (r["scene"] + ".json") for r in lines(R2 / "holdout.jsonl")))
    )
    files = {str(p.relative_to(ROOT)): digest(p.read_bytes()) for p in paths}
    sources = {
        n: digest((CODE / n).read_bytes())
        for n in ["train_r2.py", "roles_r2.py", "fastedit_r2.py", "holdout.py"]
    }
    frozen = R2 / "frozen"
    frozen.mkdir(parents=True, exist_ok=True)
    for name in sources:
        target = frozen / name
        if not target.exists():
            target.write_bytes((CODE / name).read_bytes())
    assert all(digest((frozen / name).read_bytes()) == s for name, s in sources.items())
    spec = dict(
        source=sources,
        files=files,
        parent=str(P),
        mode="sim_truth",
        execution_enabled=False,
        domain=digest((C / "domain-paired.npz").read_bytes()),
        robot=digest((B / "heads/truth.npz").read_bytes()),
        old_edit=digest((C / "edit.npz").read_bytes()),
        new_edit=digest((R2 / "training/edit.npz").read_bytes()),
    )
    freeze(R2 / "freeze.json", spec)
    print("Frozen revision", digest(spec), flush=True)


def checked():
    prior_check()
    spec = read(R2 / "freeze.json")
    sources = spec["source"].copy()
    patch = R2 / "initialization_fix.json"
    if patch.is_file():
        correction = read(patch)
        assert correction["parent"] == digest(spec)
        original = (R2 / "frozen/roles_r2.py").read_bytes()
        assert digest(original) == sources["roles_r2.py"]
        # Only move the tuple assignment above its first read. Do not change
        # any gate, policy, template, fixture, predicate, label or expected answer.
        statement = b"    first, second = nouns\n"
        guard = b"    if surfaces and not ("
        fixed = original.replace(statement, b"").replace(guard, statement + guard, 1)
        assert digest(fixed) == correction["roles"]
        sources["roles_r2.py"] = correction["roles"]
    for name, s in sources.items():
        if digest((CODE / name).read_bytes()) != s:
            raise RuntimeError("changed experiment code " + name)
    for name, s in spec["files"].items():
        if digest((ROOT / name).read_bytes()) != s:
            raise RuntimeError("changed inputs " + name)
    return digest(spec)


if __name__ == "__main__":
    lock()
    checked()
