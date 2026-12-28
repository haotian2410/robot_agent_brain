"""Download just the two no-charLM dependency parsers for the isolated V4.5 run.

python stanza_setup.py path/to/run/stanza
# use the same path as STANZA45_HOME when running stanza_slots.py
"""

import hashlib
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

VERSION = "1.11.0"


def fetch(dest, url, md5=None):
    def valid(path):
        if not path.is_file():
            return False
        with path.open("rb") as fp:
            return not md5 or hashlib.file_digest(fp, "md5").hexdigest() == md5

    if not valid(dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".part")
        for n in range(4):
            cmd = [
                "curl",
                "-fsSL",
                "--connect-timeout",
                "20",
                "--max-time",
                "1200",
                "-o",
                str(tmp),
            ]
            if not subprocess.call(
                cmd + [url + (f"?download=true&t={time.time_ns()}" if n else "")]
            ) and valid(tmp):
                tmp.replace(dest)
                break
        else:
            raise RuntimeError(f"Failed to download or verify {dest.name}")
    print(dest.name, dest.stat().st_size, flush=True)
    with dest.open("rb") as stream:
        return {
            "file": str(dest),
            "url": url,
            "sha256": hashlib.file_digest(stream, "sha256").hexdigest(),
        }


def resources(root):
    root = Path(root)
    config = root / "models" / "resources.json"
    manifest = [
        fetch(
            config,
            f"https://raw.githubusercontent.com/stanfordnlp/stanza-resources/main/resources_{VERSION}.json",
        )
    ]
    data = json.loads(config.read_text())
    with ThreadPoolExecutor(4) as pool:
        futures = []
        for lang in ("zh-hans", "en"):
            d = data[lang]
            weights = {
                k: v
                for k, v in d["packages"]["default_fast"].items()
                if k in {"tokenize", "mwt", "pos", "lemma", "depparse"}
            }
            for key, package in list(weights.items()):
                for dep in d[key][package].get("dependencies", []):
                    weights[dep["model"]] = dep["package"]
            for key, package in weights.items():
                filename = f"{key}/{package}.pt"
                url = data["url"].format(
                    resources_version=VERSION, filename=filename, lang=lang
                )
                futures.append(
                    pool.submit(
                        fetch,
                        root / "models" / lang / filename,
                        url,
                        d[key][package]["md5"],
                    )
                )
        for future in futures:
            manifest.append(future.result())
    (root / "model_manifest.json").write_text(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    resources(root)
    venv = root / "venv"
    if not (venv / "bin/python").is_file():
        subprocess.check_call([sys.executable, "-m", "venv", str(venv)])
    pip = [str(venv / "bin/python"), "-m", "pip", "install", "--no-cache-dir"]
    subprocess.check_call(
        pip
        + [
            "torch==2.8.0+cpu",
            "--index-url",
            "https://download.pytorch.org/whl/cpu",
            "--extra-index-url",
            "https://pypi.org/simple",
        ]
    )
    subprocess.check_call(pip + [f"stanza=={VERSION}"])
