#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "Usage: [GPUS=2] [NODES=1] [PYTHON=python3] bash examples/verl/grpo.sh DATA_DIR MODEL_PATH [--run]" >&2
}

if [[ $# -lt 2 || $# -gt 3 ]]; then
  usage
  exit 2
fi

DATA_DIR="$1"
MODEL_PATH="$2"
RUN=0

if [[ -z "${DATA_DIR}" || -z "${MODEL_PATH}" ]]; then
  echo "error: DATA_DIR and MODEL_PATH must be non-empty" >&2
  usage
  exit 2
fi

if [[ "${DATA_DIR}" == "--run" || "${MODEL_PATH}" == "--run" ]]; then
  echo "error: --run is only allowed as the final argument" >&2
  usage
  exit 2
fi

if [[ $# -eq 3 ]]; then
  if [[ "$3" != "--run" ]]; then
    echo "error: unexpected trailing argument: $3 (only --run is supported)" >&2
    usage
    exit 2
  fi
  RUN=1
fi

GPUS="${GPUS:-2}"
NODES="${NODES:-1}"
PYTHON="${PYTHON:-python3}"

if ! command -v "${PYTHON}" >/dev/null 2>&1; then
  echo "error: python interpreter not found: ${PYTHON}" >&2
  exit 2
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
CONFIG_DIR="${SCRIPT_DIR}/config"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../.." && pwd -P)"

if [[ ! -f "${CONFIG_DIR}/labdojo_grpo.yaml" || -L "${CONFIG_DIR}/labdojo_grpo.yaml" ]]; then
  echo "error: missing native config ${CONFIG_DIR}/labdojo_grpo.yaml" >&2
  exit 2
fi

export PYTHONPATH="${REPO_ROOT}${PYTHONPATH:+:${PYTHONPATH}}"

PREFLIGHT_OUT="$("${PYTHON}" -B - "${DATA_DIR}" "${MODEL_PATH}" "${GPUS}" "${NODES}" "${RUN}" "${CONFIG_DIR}/labdojo_grpo.yaml" <<'PY'
from importlib.util import find_spec
import json
import os
from pathlib import Path
import re
import sys

from labdojo.train.adapters.recipe import _quote, _verified


def main():
    raw_data, raw_model, raw_gpus, raw_nodes, raw_run = sys.argv[1:6]
    if not re.fullmatch(r"[1-9][0-9]*", raw_gpus) or not re.fullmatch(r"[1-9][0-9]*", raw_nodes):
        raise ValueError("GPUS and NODES must be positive integers")
    gpus, nodes = int(raw_gpus), int(raw_nodes)
    run_mode = raw_run == "1"

    _quote(raw_data)
    data_path = Path(raw_data)
    if data_path.is_symlink() or not data_path.is_dir():
        raise ValueError("DATA_DIR must be an existing directory")
    root = data_path.resolve(strict=True)
    _quote(root)
    meta = _verified(root)

    if any((root / sub).exists() or (root / sub).is_symlink() for sub in ("run", "checkpoints")):
        raise ValueError("output directory already in use, prepare a fresh recipe")

    total = gpus * nodes
    batch = max(8, total)
    if meta["train_size"] % batch or batch % total or meta["validation_size"] % total:
        raise ValueError(
            "train_size must be a multiple of the batch and both batch and validation must divide evenly across GPUs"
        )

    _quote(raw_model)
    model_path = Path(raw_model)
    if model_path.is_symlink() or not model_path.is_dir():
        raise ValueError("MODEL_PATH must be an existing local model directory")
    model = model_path.resolve(strict=True)
    quoted_model = _quote(model)
    for required in ("config.json", "tokenizer_config.json"):
        file_path = model / required
        if not file_path.is_file():
            raise ValueError("pass a local text chat model with its tokenizer")
        parsed = json.loads(file_path.read_text(encoding="utf-8"))
        if type(parsed) is not dict:
            raise ValueError(f"invalid local model metadata in {required}")
        if "auto_map" in parsed:
            raise ValueError("custom remote-code auto_map models are not permitted")

    from omegaconf import OmegaConf
    from labdojo.train.adapters.local_chat import check_rollout_model

    limits = OmegaConf.load(sys.argv[6]).data
    check_rollout_model(model, root, max_prompt=limits.max_prompt_length, max_response=limits.max_response_length)
    if run_mode:
        import torch
        from labdojo.train.adapters.sft import _has_weights

        if nodes > 1 and not os.environ.get("RAY_ADDRESS"):
            raise ValueError("set RAY_ADDRESS for a preconfigured multi-node Ray cluster")
        if (not os.environ.get("RAY_ADDRESS") and torch.cuda.device_count() < gpus) or find_spec("vllm") is None:
            raise RuntimeError("execution requires vLLM and the configured CUDA workers")
        if not _has_weights(model):
            raise ValueError("execution requires local model weights")

    print(root)
    print(quoted_model)
    print(meta["seed"])
    print(batch)
    print(min(total * 2, 16))
    print(gpus)
    print(nodes)


try:
    main()
except (ValueError, RuntimeError, OSError, json.JSONDecodeError) as exc:
    print(f"grpo.sh: {exc}", file=sys.stderr)
    sys.exit(2)
PY
)"

{
  IFS= read -r RESOLVED_DATA_DIR
  IFS= read -r QUOTED_MODEL_PATH
  IFS= read -r DATA_SEED
  IFS= read -r BATCH_SIZE
  IFS= read -r NUM_WORKERS
  IFS= read -r VALIDATED_GPUS
  IFS= read -r VALIDATED_NODES
} <<< "${PREFLIGHT_OUT}"

CMD=(
  "${PYTHON}" -B -m verl.trainer.main_ppo
  --config-dir "${CONFIG_DIR}"
  --config-name labdojo_grpo
  "data.seed=${DATA_SEED}"
  "data.train_batch_size=${BATCH_SIZE}"
  "actor_rollout_ref.model.path=${QUOTED_MODEL_PATH}"
  "actor_rollout_ref.actor.ppo_mini_batch_size=${BATCH_SIZE}"
  "actor_rollout_ref.rollout.agent.num_workers=${NUM_WORKERS}"
  "trainer.n_gpus_per_node=${VALIDATED_GPUS}"
  "trainer.nnodes=${VALIDATED_NODES}"
)

if [[ "${RUN}" -eq 0 ]]; then
  CMD+=(--cfg job --resolve)
fi

exec env \
  HF_HUB_OFFLINE=1 \
  HF_DATASETS_OFFLINE=1 \
  TRANSFORMERS_OFFLINE=1 \
  RAY_USAGE_STATS_ENABLED=0 \
  LABDOJO_RL_DIR="${RESOLVED_DATA_DIR}" \
  "${CMD[@]}"
