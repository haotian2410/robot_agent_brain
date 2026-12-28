"""Everything mutable in this experiment lives below an explicit V4.6 run."""
from pathlib import Path
import os
import json
import time
from shared45 import read, save, digest, freeze, quant

BASE = Path(__file__).resolve().parents[3]
ROOT = Path(os.environ["F"]).resolve()
if ROOT.parent != BASE / "var/fusion-v46":
    raise RuntimeError("choose a new V4.6 output folder")
B = ROOT / "baselines"
C = ROOT / "classification"
OLD = Path(os.environ["Q"])
HISTORY = Path(os.environ["K"])
if Path(os.environ['R']).resolve().parent != BASE / "var/fusion-v45":
    raise ValueError("unexpected source")
MODEL = "Qwen3-0.6B"
EMBED = "http://127.0.0.1:8160/v1"
CHAT = "http://127.0.0.1:8167/v1"
LABELS_EDIT = ("add", "remove", "update_properties", "standard")
def ms(start):
    return round((time.perf_counter()-start)*1000,3)
def dump_jsonl(path, items):
    payload="".join(json.dumps(i, ensure_ascii=False, allow_nan=False)+"\n" for i in items)
    path.parent.mkdir(parents=True,exist_ok=True)
    if path.exists() and path.read_text()!=payload:
        raise ValueError("sealed data differ " + str(path))
    path.write_text(payload)
def lines(path):
    return [json.loads(x) for x in path.read_text().splitlines() if x]

