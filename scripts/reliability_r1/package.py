"""Build two verified source snapshots and a reversible R1-only patch.

Run in the isolated Brain checkout with RR pointing to its initial inventory.
The source checkout is read-only. All patch writes run inside a temporary tree.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import io
import json
import os
import subprocess
import tarfile
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]
SEMANTICS = ("scripts/fusion/v48/", "scripts/fusion/v49/")


def git(directory: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(directory), *args])


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fingerprint(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def inventory(root: Path) -> dict[str, str]:
    paths = (
        git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
        .decode()
        .split("\0")
    )
    results = {}
    for key in sorted(set(paths) - {""}):
        file = root / key
        if file.is_symlink() or "\n" in key or not file.is_file():
            raise ValueError(f"Unsupported file {key}")
        results[key] = fingerprint(file)
    return results


def source_snapshot(path: Path, entries, emit_to: Path | None = None) -> None:
    tmp = path.with_suffix(".partial")
    wanted = {}
    with tarfile.open(tmp, "w:gz", compresslevel=2) as out:
        for key, data, mode, digest in entries:
            if sha(data) != digest:
                raise ValueError(f"Source drift {key}")
            if emit_to:
                dest = emit_to / key
                dest.parent.mkdir(exist_ok=True, parents=True)
                dest.write_bytes(data)
                dest.chmod(mode)
            wanted[key] = digest
            entry = tarfile.TarInfo(key)
            entry.size = len(data)
            entry.mode = mode
            out.addfile(entry, io.BytesIO(data))
    with tarfile.open(tmp, "r|gz") as tf:
        actual = {e.name: sha(tf.extractfile(e).read()) for e in tf if e.isfile()}
        if actual != wanted:
            raise ValueError("Corrupted source archive")
    tmp.replace(path)


def initial(reference: dict[str, str], small: Path):
    remaining = reference.copy()
    with tarfile.open(small, "r|gz") as tf:
        for member in tf:
            if member.name in remaining and member.isfile():
                yield (
                    member.name,
                    tf.extractfile(member).read(),
                    member.mode & 0o777,
                    remaining.pop(member.name),
                )
    for key, digest in sorted(remaining.items()):
        yield (
            key,
            (BASE / key).read_bytes(),
            (BASE / key).stat().st_mode & 0o777,
            digest,
        )


def make_patch(stage: Path, names: list[str], file: Path) -> None:
    lines = []
    for name in names:
        before, after = stage / name, BASE / name
        if not after.is_file():
            raise ValueError("This release never deletes sources")
        new = not before.exists()
        old_lines = (
            () if new else before.read_bytes().decode().splitlines(keepends=True)
        )
        after_lines = after.read_bytes().decode().splitlines(keepends=True)
        lines.append(f"diff --git a/{name} b/{name}\n")
        if new:
            lines.append(
                "new file mode 100755\n"
                if after.stat().st_mode & 0o111
                else "new file mode 100644\n"
            )
        for line in difflib.unified_diff(
            old_lines,
            after_lines,
            fromfile="/dev/null" if new else f"a/{name}",
            tofile=f"b/{name}",
        ):
            lines.append(line)
            if not line.endswith("\n"):
                lines.append("\n\\ No newline at end of file\n")
    file.write_bytes("".join(lines).encode())


def apply(work: Path, patch: Path, reverse: bool = False) -> None:
    args = ["apply", "--whitespace=error-all"]
    if reverse:
        args.append("--reverse")
    git(work, *args, "--check", str(patch))
    git(work, *args, str(patch))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, default=os.getenv("RR"))
    parser.add_argument(
        "--source", type=Path, default=os.getenv("R1_SOURCE") or os.getenv("ORIG")
    )
    args = parser.parse_args()
    root = args.run.resolve(strict=True)
    if not root.is_relative_to(BASE / "var/reliability-r1") or root.is_relative_to(
        BASE / ".git"
    ):
        raise ValueError("Use a private reliability-r1 run")
    out, before = root / "integration", root / "baseline"
    init = {s[66:]: s[:64] for s in (before / "files.sha256").read_text().splitlines()}
    if not init or any(Path(s).is_absolute() or ".." in Path(s).parts for s in init):
        raise ValueError("Bad initial inventory")
    curr = inventory(BASE)
    if set(init) - set(curr):
        raise ValueError("File missing from current checkout")
    delta = [s for s in curr if init.get(s) != curr[s]]
    upstream = [s for s in delta if s.startswith(SEMANTICS)]
    own = [s for s in delta if s not in upstream]
    if not own or any(
        not s.startswith(
            (
                "brain_tests/test_r1_",
                "brain_tests/test_reliability_r1_",
                "docs/reliability_r1.md",
                "scripts/reliability_r1/",
                "src/robot_agent_brain/",
            )
        )
        for s in own
    ):
        raise ValueError("Unrelated changes detected")
    base_archive = before / "workspace-before.tar.gz"
    private = out / "workspace-r1.tar.gz"
    src_patch = out / "semantic-upstream.patch"
    own_patch = out / "reliability-r1.patch"
    mid = init | {s: curr[s] for s in upstream}
    with tempfile.TemporaryDirectory(dir=root / "tmp") as name:
        stage = Path(name)
        git(stage, "init", "-q")
        source_snapshot(base_archive, initial(init, before / "source.tgz"), stage)
        make_patch(stage, upstream, src_patch)
        if upstream:
            apply(stage, src_patch)
        if inventory(stage) != mid:
            raise ValueError("Source variants did not compose")
        make_patch(stage, own, own_patch)
        apply(stage, own_patch)
        if inventory(stage) != curr:
            raise ValueError("Candidate differs from patch output")
        source_snapshot(
            private,
            (
                (s, (stage / s).read_bytes(), (stage / s).stat().st_mode & 0o777, h)
                for s, h in curr.items()
            ),
        )
        apply(stage, own_patch, True)
        if inventory(stage) != mid:
            raise ValueError("Semantic branch not preserved")
        if upstream:
            apply(stage, src_patch, True)
        if inventory(stage) != init:
            raise ValueError("Rollback not identical to initial snapshot")
    (out / "workspace-r1.sha256").write_text(
        "".join(f"{h}  {s}\n" for s, h in curr.items())
    )
    original = {}
    if args.source:
        source = args.source.resolve(strict=True)
        if source == BASE:
            raise ValueError("Do not use this checkout as the independent source")
        # Check only. Never stage, modify, create branches or restore files in source.
        p = subprocess.run(
            ["git", "-C", str(source), "apply", "--check", str(own_patch)],
            capture_output=True,
        )
        other = inventory(source)
        original = {
            "source": str(source),
            "branch": git(source, "branch", "--show-current").decode().strip(),
            "check_only": True,
            "applies": p.returncode == 0,
            "new_or_different_files": sorted(
                s for s in other.keys() | mid.keys() if other.get(s) != mid.get(s)
            ),
        }
    result = {
        "head": (before / "head").read_text().strip(),
        "branch": git(BASE, "branch", "--show-current").decode().strip(),
        "initial_count": len(init),
        "current_count": len(curr),
        "semantic_files": upstream,
        "r1_files": own,
        "verified": [
            "initial_inventory",
            "semantic_patch",
            "r1_patch",
            "full_archive",
            "reverse_r1",
            "reverse_semantic",
        ],
        "original": original,
        "sha256": {
            str(p.relative_to(root)): fingerprint(p)
            for p in [
                base_archive,
                private,
                src_patch,
                own_patch,
                out / "workspace-r1.sha256",
            ]
        },
    }
    (out / "rollback.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    )
    print(
        "Verified",
        len(init),
        "+",
        len(upstream),
        "upstream deltas and",
        len(own),
        "R1 deltas ->",
        len(curr),
        "source files.",
        original,
    )


if __name__ == "__main__":
    main()
