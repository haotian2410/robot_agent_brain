"""Verify readouts, code and previous sealed files independently of evaluation."""

from pathlib import Path
from locked_r2 import checked as r2_lock
from paths46 import ROOT, read, digest, freeze, lines

HERE = Path(__file__).resolve().parent
R3 = ROOT / "round3"
CORE = ("roles_r3", "metrics_r3", "geometry_r3", "guard_r3", "fastedit_r3", "train_r3", "lock_r3")


def manifest():
    files = [R3 / "training" / n for n in ("edit.npz", "edit.json", "labels.json")]
    files.extend(ROOT / "round2" / n for n in ("supplement.json", "supplement.jsonl"))
    return dict(
        parent=r2_lock(),
        files={str(p.relative_to(ROOT)): digest(p.read_bytes()) for p in files},
        code={f"{n}.py": digest((HERE / f"{n}.py").read_bytes()) for n in CORE},
    )


def checked():
    m = manifest()
    if read(R3 / "lock.json") != m:
        raise RuntimeError("sealed algorithm changed")
    return digest(m)


def dataset(name):
    path = ROOT / "inputs" / (name + ".jsonl")
    cases = lines(path)
    info = read(R3 / "datasets" / f"{name}.json")
    if info["file"] != digest(path.read_bytes()) or info["lock"] != checked():
        raise ValueError("holdout lock mismatch")
    for row in cases:
        scene = ROOT / "inputs/scenes" / (row["scene"] + ".json")
        if info["scenes"][row["scene"]] != digest(scene.read_bytes()):
            raise ValueError("fixture drift")
    return cases


if __name__ == "__main__":
    freeze(R3 / "lock.json", manifest())
    print(checked())
