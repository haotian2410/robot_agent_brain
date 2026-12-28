"""Prepare paired OLS artifacts using the same effective config as serve."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from robot_agent_brain.config import BrainConfig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--joint-inventory', required=True)
    args = parser.parse_args()
    config = BrainConfig.load(args.config)
    if not config.asset_library_root or not config.asset_geometry_cache:
        raise ValueError('OLS asset root and geometry cache must be configured')
    root = Path(config.asset_library_root).resolve()
    # Published snapshots share the default launch command. Keep pinned overrides strict.
    config_dir = Path(__file__).resolve().parents[1] / "config"
    if Path(args.manifest).resolve() == config_dir / "ols_1_0_8_latest_manifest.json":
        from robot_agent_brain.adapters.ols_index import index_by_id
        actual = {kind: set(index_by_id(json.loads(
            (root / f"{kind}s/{kind}_index.json").read_text(encoding="utf8"))))
            for kind in ("scene", "model", "robot")}
        for name in ("ols_1_0_8_899ea2a_manifest.json", "ols_eb8e0ec_manifest.json"):
            candidate = config_dir / name
            doc = json.loads(candidate.read_text(encoding="utf8"))
            if all(ids == set(doc[f"{kind}_ids"]) for kind, ids in actual.items()):
                args.manifest = str(candidate)
                break
    cache = Path(config.asset_geometry_cache).resolve()
    joints = Path(args.joint_inventory).resolve()
    if cache == joints:
        raise ValueError('Geometry cache and joint inventory must be different files')
    print(f'OLS data: {root}', flush=True)
    print(f'Geometry cache: {cache}', flush=True)
    print(f'Joint inventory: {joints}', flush=True)
    if not config.default_scene or not Path(config.default_scene).is_file():
        raise ValueError(f'Default scene missing; check config/OLS compatibility: {config.default_scene}')
    # Reuse the metadata-only builder: never derive geometry from old OBJ caches.
    subprocess.run([
        sys.executable, str(Path(__file__).with_name('build_ols_geometry_cache.py')),
        '--asset-root', str(root), '--manifest', args.manifest,
        '--output', str(cache), '--joint-output', str(joints),
    ], check=True)
    catalog = config.load_assets().catalog_snapshot()
    print(f'assets_load_ok: models={len(catalog.models)}, robots={len(catalog.robots)}', flush=True)


if __name__ == '__main__':
    main()
