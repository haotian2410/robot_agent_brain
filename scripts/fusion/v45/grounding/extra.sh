#!/usr/bin/env bash
# Run under with_model.sh embed + 27b, after the main pairing.
set -euo pipefail
sha256sum -c "$Q/baseline/extra.sha256"
(cd "$M" && sha256sum -c "$Q/baseline/verified.sha256")
python -m grounding.cache external
python -m grounding.global_frames external
python -m grounding.replay round2,role_check,combined,terms,aligned,final external
python -m grounding.timing --external
python -m grounding.stability --external
python -m grounding.field --external
