"""Offline SFT preflight for TRL dispatch examples. The trainer belongs to the caller."""

import json
from pathlib import Path

from ..sft_data import verified_sft_rows


REQUIRED_TRL_VERSION = "1.20.0"
_WEIGHT_FILES = (
    "model.safetensors",
    "model.safetensors.index.json",
)


def require_trl():
    import trl

    installed = getattr(trl, "__version__", None)
    if installed != REQUIRED_TRL_VERSION:
        raise RuntimeError(
            f"examples/trl/sft.py requires trl=={REQUIRED_TRL_VERSION}, found {installed!r}"
        )
    return installed


def _check_local_dir(path, label):
    target = Path(path)
    if target.is_symlink() or not target.is_dir():
        raise ValueError(f"{label} must be an existing local directory: {target}")
    return target


def _check_regular_file(path, label):
    target = Path(path)
    if target.is_symlink() or not target.is_file():
        raise ValueError(f"{label} must be a regular local file: {target}")
    return target


def _check_new_output(path):
    target = Path(path)
    if target.is_symlink() or target.exists():
        raise ValueError(f"output directory already exists, pass a new path: {target}")
    return target


def _load_json_file(path, label):
    _check_regular_file(path, label)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"invalid JSON in {label}: {path}") from exc
    if type(data) is not dict:
        raise ValueError(f"{label} must be a JSON object: {path}")
    return data


def _validate_model_dir(model_path):
    model_dir = _check_local_dir(model_path, "model")
    config_data = _load_json_file(model_dir / "config.json", "model config.json")
    tokenizer_data = _load_json_file(model_dir / "tokenizer_config.json", "tokenizer_config.json")
    if "auto_map" in config_data or "auto_map" in tokenizer_data:
        raise ValueError("models with auto_map remote code are forbidden")
    if not any((model_dir / name).is_file() and not (model_dir / name).is_symlink() for name in _WEIGHT_FILES):
        raise ValueError(f"local model weights not found in {model_dir}")
    return model_dir


def _load_train_rows(data_path, *, source, expected=None):
    """Bind the train file and recipe to a replay of the original host archive."""
    data_dir = _check_local_dir(data_path, "data")
    train_file = _check_regular_file(data_dir / "train.parquet", "train.parquet")
    _, rows = verified_sft_rows(source, data_dir, expected)
    return train_file, rows


def _model_max_positions(config):
    text_cfg = config.get_text_config() if hasattr(config, "get_text_config") else config
    for attr in ("max_position_embeddings", "n_positions", "seq_length"):
        value = getattr(text_cfg, attr, None)
        if type(value) is int and value > 0:
            return value
    return None


def _one_spans(mask):
    spans = []
    index = 0
    length = len(mask)
    while index < length:
        if mask[index] == 1:
            end = index
            while end < length and mask[end] == 1:
                end += 1
            spans.append((index, end))
            index = end
        else:
            index += 1
    return spans


def _verify_masks_and_lengths(rows, tokenizer, chat_template, max_length, model_max_pos):
    """Verify every demonstration has exact two-turn assistant masks and zero truncation."""
    from trl.chat_template_utils import parse_response

    expected = []
    max_seq_len = 0
    total_tokens = 0
    supervised_tokens = 0

    for index, row in enumerate(rows):
        messages = row["messages"]
        tools = json.loads(row["tools"]) if "tools" in row else None
        try:
            processed = tokenizer.apply_chat_template(
                messages,
                tools=tools,
                tokenize=True,
                return_dict=True,
                return_assistant_tokens_mask=True,
                chat_template=chat_template,
            )
        except Exception as exc:
            raise ValueError(f"chat template failed on row {index}") from exc

        input_ids = processed.get("input_ids")
        assistant_masks = processed.get("assistant_masks")
        if type(input_ids) is not list or not input_ids or not all(type(t) is int for t in input_ids):
            raise ValueError(f"row {index} produced invalid input_ids")
        if (
            type(assistant_masks) is not list
            or len(assistant_masks) != len(input_ids)
            or not all(type(b) is int and b in (0, 1) for b in assistant_masks)
        ):
            raise ValueError(f"row {index} is missing a valid assistant_masks vector")

        seq_len = len(input_ids)
        if seq_len > min(max_length, tokenizer.model_max_length):
            raise ValueError(
                f"row {index} token length {seq_len} exceeds the tokenizer or training limit, truncation is forbidden"
            )
        if model_max_pos is not None and seq_len > model_max_pos:
            raise ValueError(
                f"row {index} token length {seq_len} exceeds model context limit {model_max_pos}, truncation is forbidden"
            )

        spans = _one_spans(assistant_masks)
        if not spans:
            raise ValueError(f"row {index} has an empty assistant loss mask")
        if len(spans) != 2:
            raise ValueError(
                f"row {index} must have exactly 2 assistant loss spans (inspect and submit), got {len(spans)}"
            )
        (s0, e0), (s1, e1) = spans
        if s0 == 0:
            raise ValueError(f"row {index} includes user prompt tokens in loss mask")
        if s1 <= e0:
            raise ValueError(f"row {index} does not separate the two assistant spans across the user receipt")

        for (start, end), position in zip(spans, (1, 3), strict=True):
            target = messages[position]
            if tools:
                # Compare the exact live prefix and parse using GRPO's actual decoder.
                prefix = tokenizer.apply_chat_template(
                    messages[:position], tools=tools, chat_template=chat_template,
                    add_generation_prompt=True, return_dict=True,
                )["input_ids"]
                if prefix != input_ids[:start]:
                    raise ValueError(f"row {index} tool supervision differs from generation prompt")
                response = parse_response(tokenizer, input_ids[start:end], prefix=prefix, tools=tools)
                function = target["tool_calls"][0]["function"]
                wanted = {"name": function["name"], "arguments": json.loads(function["arguments"])}
                calls = response.get("tool_calls") or []
                if len(calls) != 1 or calls[0].get("function") != wanted:
                    raise ValueError(f"row {index} does not round-trip the tool call")
            elif tokenizer.decode(input_ids[start:end], skip_special_tokens=True).strip() != target["content"]:
                raise ValueError(f"row {index} assistant loss span differs from the expected action")

        prompt_region = tokenizer.decode(input_ids[:s0], skip_special_tokens=True)
        receipt_region = tokenizer.decode(input_ids[e0:s1], skip_special_tokens=True)
        if messages[0]["content"] not in prompt_region:
            raise ValueError(f"row {index} user prompt is not fully excluded from the loss mask")
        if messages[2]["content"] not in receipt_region:
            raise ValueError(f"row {index} public receipt is not fully excluded from the loss mask")

        labels = [tid if bit == 1 else -100 for tid, bit in zip(input_ids, assistant_masks, strict=True)]
        expected.append({"input_ids": input_ids, "labels": labels, "spans": spans})
        max_seq_len = max(max_seq_len, seq_len)
        total_tokens += seq_len
        supervised_tokens += sum(assistant_masks)

    return expected, {
        "max_seq_len": max_seq_len,
        "total_tokens": total_tokens,
        "supervised_tokens": supervised_tokens,
    }
