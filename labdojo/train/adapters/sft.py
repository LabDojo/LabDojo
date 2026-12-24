"""Validate local dispatch training dialogues against verl multi-turn SFT."""

import json
from pathlib import Path

from ..sft_data import verified_sft_rows
from .verl_grpo import require_verl


def _training_messages(path, *, source, expected=None):
    if path.name != "train.parquet" or path.is_symlink() or not path.is_file():
        raise ValueError("pass the verified local train.parquet")
    _, rows = verified_sft_rows(source, path.parent, expected)
    return [row["messages"] for row in rows]


def _render(tokenizer, prefix, *, generation=False):
    rendered = tokenizer.apply_chat_template(prefix, tokenize=False, add_generation_prompt=generation)
    return rendered, tokenizer(rendered, add_special_tokens=False)["input_ids"]


def _expected_mask(tokenizer, messages):
    """Derive target boundaries from the real conversation prefixes and generation prompts."""
    previous_text, previous_ids = "", []
    mask = []
    for index, message in enumerate(messages):
        prefix = messages[:index + 1]
        text, ids = _render(tokenizer, prefix)
        size = len(previous_ids)
        if not text.startswith(previous_text) or ids[:size] != previous_ids or len(ids) <= size:
            raise ValueError("chat template does not preserve complete conversation prefixes")
        if message["role"] == "user":
            if message["content"] not in text[len(previous_text):]:
                raise ValueError("chat template omits user content")
            mask.extend([0] * (len(ids) - size))
        else:
            prompt, prompt_ids = _render(tokenizer, prefix[:-1], generation=True)
            start = len(prompt_ids)
            if (not prompt.startswith(previous_text) or not text.startswith(prompt)
                    or prompt_ids[:size] != previous_ids or ids[:start] != prompt_ids
                    or not size < start < len(ids)):
                raise ValueError("chat template does not delimit the assistant generation prompt")
            if message["content"] not in text[len(prompt):] or tokenizer.unk_token_id in ids[start:]:
                raise ValueError("chat template omits or cannot encode assistant content")
            mask.extend([0] * (start - size))
            mask.extend([1] * (len(ids) - start))
        previous_text, previous_ids = text, ids
    return previous_ids, mask


def _preflight(path, model, messages, data_options):
    from jinja2 import TemplateError
    from transformers import AutoConfig, AutoModelForCausalLM
    from verl.utils import hf_processor, hf_tokenizer
    from verl.utils.dataset.multiturn_sft_dataset import MultiTurnSFTDataset

    local = {"trust_remote_code": False, "local_files_only": True}
    config = AutoConfig.from_pretrained(str(model), **local)
    tokenizer = hf_tokenizer(str(model), **local)
    processor = hf_processor(str(model), **local)
    if (type(config) not in AutoModelForCausalLM._model_mapping or config.is_encoder_decoder
            or processor is not None or not tokenizer.chat_template):
        raise ValueError("pass a local text causal language model with a chat template")

    limits = (data_options["max_length"], tokenizer.model_max_length, getattr(config, "max_position_embeddings", None))
    token_limit = min(limit for limit in limits if type(limit) is int and limit > 0)
    try:
        dataset = MultiTurnSFTDataset(str(path), tokenizer, data_options)
    except (AssertionError, IndexError, TypeError, ValueError, TemplateError) as error:
        raise ValueError(f"chat template is incompatible with the verl multi-turn dataset: {error}") from error
    if dataset.messages != messages:
        raise ValueError("verl loaded a different set of training conversations")
    for index, row in enumerate(messages):
        try:
            ids, mask = _expected_mask(tokenizer, row)
            if len(ids) > token_limit:
                raise ValueError(f"sequence has {len(ids)} tokens, exceeding the {token_limit} token limit")
            if any(not 0 <= token < config.vocab_size for token in ids):
                raise ValueError("chat template produced a token outside the model vocabulary")
            sample = dataset[index]
        except (AssertionError, IndexError, TypeError, ValueError, TemplateError) as error:
            raise ValueError(f"training row {index + 1}: {error}") from error
        if (sample["input_ids"].tolist() != ids or sample["loss_mask"].tolist() != mask
                or "multi_modal_inputs" in sample):
            raise ValueError(f"training row {index + 1}: verl input IDs or assistant loss mask differ from the chat template")


def _has_weights(model):
    for name in ("model.safetensors", "pytorch_model.bin"):
        if (model / name).is_file():
            return True
        index = model / f"{name}.index.json"
        if not index.is_file():
            continue
        try:
            metadata = json.loads(index.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if not isinstance(metadata, dict) or not isinstance(metadata.get("metadata"), dict):
            continue
        mapping = metadata.get("weight_map")
        if isinstance(mapping, dict) and mapping and all(
            isinstance(shard, str) and Path(shard).name == shard and (model / shard).is_file()
            for shard in mapping.values()
        ):
            return True
    return False


def check_sft(data_path, model, *, source, expected=None, gpus=1, batch_size=4, max_length=2048):
    """Check all training rows using the local model template and verl's dataset."""
    for name, value in (("gpus", gpus), ("batch_size", batch_size), ("max_length", max_length)):
        if type(value) is not int or value < 1:
            raise ValueError(f"{name} must be a positive integer")

    data = Path(data_path).expanduser()
    model = Path(model).expanduser().resolve()
    if not all((model / name).is_file() for name in ("config.json", "tokenizer_config.json")):
        raise ValueError("pass a local text chat model directory with its tokenizer")

    require_verl()
    messages = _training_messages(data, source=source, expected=expected)
    count = len(messages)
    if not count or count % batch_size or batch_size % gpus:
        raise ValueError("training rows must be a nonempty multiple of batch_size, and batch_size a multiple of gpus")
    data_options = {
        "messages_key": "messages", "pad_mode": "no_padding", "truncation": "error",
        "max_length": max_length, "ignore_input_ids_mismatch": False,
    }
    _preflight(data.resolve(), model, messages, data_options)
    return {"samples": count, "has_weights": _has_weights(model)}
