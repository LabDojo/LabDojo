#!/usr/bin/env bash
set -euo pipefail

usage() {
    echo "Usage: bash examples/verl/sft.sh --source ARCHIVE [--expected SHA256] DATA_DIR MODEL_PATH NEW_OUT [--run]" >&2
    echo "Optional settings: GPUS=1 BATCH_SIZE=4 MAX_LENGTH=2048 LABDOJO_PYTHON=python" >&2
    exit 2
}

[[ "${1:-}" == --source && -n "${2:-}" ]] || usage
archive=$2
shift 2
expected=""
if [[ "${1:-}" == --expected ]]; then
    [[ -n "${2:-}" ]] || usage
    expected=$2
    shift 2
fi
if [[ $# -ne 3 && ( $# -ne 4 || "${4:-}" != --run ) ]]; then
    usage
fi

export GPUS="${GPUS:-1}" BATCH_SIZE="${BATCH_SIZE:-4}" MAX_LENGTH="${MAX_LENGTH:-2048}"
for setting in GPUS BATCH_SIZE MAX_LENGTH; do
    if [[ ! "${!setting}" =~ ^[1-9][0-9]*$ ]]; then
        echo "$setting must be a positive integer" >&2
        exit 2
    fi
done

if [[ ! -d "$1" || ! -d "$2" || -z "$3" ]]; then
    echo "Pass a local training data directory, a local model directory and a new output path" >&2
    exit 2
fi

example_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
python_bin="${LABDOJO_PYTHON:-python}"
run="${4:-}"
LABDOJO_SFT_DATA=$(cd -- "$1" && pwd -P)
LABDOJO_SFT_MODEL=$(cd -- "$2" && pwd -P)
case "$3" in
    /*) LABDOJO_SFT_OUT="$3" ;;
    *) LABDOJO_SFT_OUT="$PWD/$3" ;;
esac
if [[ -e "$LABDOJO_SFT_OUT" || -L "$LABDOJO_SFT_OUT" ]]; then
    echo "SFT output must be a new directory" >&2
    exit 2
fi

export LABDOJO_SFT_DATA LABDOJO_SFT_MODEL LABDOJO_SFT_OUT
export HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 TRANSFORMERS_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1
PYTHONPATH="$example_dir/../..${PYTHONPATH:+:$PYTHONPATH}" "$python_bin" - "$run" "$archive" "$expected" <<'PY'
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import sys

from labdojo.train.adapters.sft import check_sft

with redirect_stdout(sys.stderr):
    report = check_sft(
        Path(os.environ["LABDOJO_SFT_DATA"]) / "train.parquet",
        os.environ["LABDOJO_SFT_MODEL"],
        source=sys.argv[2], expected=sys.argv[3] or None,
        gpus=int(os.environ["GPUS"]),
        batch_size=int(os.environ["BATCH_SIZE"]),
        max_length=int(os.environ["MAX_LENGTH"]),
    )
print(json.dumps(report), file=sys.stderr)

if sys.argv[1] == "--run":
    import torch

    if not report["has_weights"]:
        raise SystemExit("Execution requires complete local model weights")
    gpus = int(os.environ["GPUS"])
    if torch.cuda.device_count() < gpus:
        raise SystemExit(f"Execution requires {gpus} visible CUDA devices")
PY

config=(--config-path "$example_dir/config" --config-name labdojo_sft)
if [[ "$run" != --run ]]; then
    exec "$python_bin" -m verl.trainer.sft_trainer "${config[@]}" --cfg job --resolve
fi

umask 077
mkdir -p -- "$(dirname -- "$LABDOJO_SFT_OUT")"
mkdir -- "$LABDOJO_SFT_OUT"
printf '*\n' > "$LABDOJO_SFT_OUT/.gitignore"
unset DIST_INIT_METHOD
exec "$python_bin" -m torch.distributed.run --standalone --nnodes=1 \
    --nproc-per-node="$GPUS" -m verl.trainer.sft_trainer "${config[@]}"
