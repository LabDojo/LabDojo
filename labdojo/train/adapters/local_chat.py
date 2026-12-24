"""Greedy inference with a trusted local Hugging Face text model, loaded once."""

from pathlib import Path

from .dialogue import decision


def local_chat(model, *, device="cpu", max_new_tokens=96):
    root = Path(model).expanduser().resolve(strict=True)
    if not root.is_dir() or device not in ("cpu", "cuda"):
        raise ValueError("provide a local chat model and a cpu or cuda device")
    if type(max_new_tokens) is not int or not 1 <= max_new_tokens <= 1024:
        raise ValueError("invalid decision token limit")

    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    if device == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA unavailable for local inference")
    options = {"local_files_only": True, "trust_remote_code": False}
    tokenizer = AutoTokenizer.from_pretrained(root, **options)
    if not tokenizer.chat_template or tokenizer.eos_token_id is None:
        raise ValueError("a chat template and end token are required")
    text_model = AutoModelForCausalLM.from_pretrained(root, use_safetensors=True, **options).to(device).eval()
    limits = [tokenizer.model_max_length, getattr(text_model.config, "max_position_embeddings", None)]
    limit = min((n for n in limits if type(n) is int and n > 0), default=None)

    @torch.inference_mode()
    def predict(messages):
        inputs = tokenizer.apply_chat_template(messages, tokenize=True, add_generation_prompt=True,
                                               return_tensors="pt", return_dict=True).to(device)
        length = inputs["input_ids"].shape[-1]
        if limit and length + max_new_tokens > limit:
            raise ValueError("chat history and response budget exceed the local model context")
        result = text_model.generate(**inputs, max_new_tokens=max_new_tokens, do_sample=False,
                                     num_beams=1, num_return_sequences=1, return_dict_in_generate=False,
                                     pad_token_id=tokenizer.eos_token_id)
        tokens = result[0, length:].tolist()
        stop = text_model.generation_config.eos_token_id
        stops = stop if isinstance(stop, (tuple, list)) else [tokenizer.eos_token_id if stop is None else stop]
        if not tokens or tokens[-1] not in stops:
            return None  # A truncated or malformed reply consumes a training turn.
        return decision(tokenizer.decode(tokens[:-1], skip_special_tokens=False))

    return predict


def check_rollout_model(model, dataset, *, max_prompt, max_response):
    """Check the local text model and all distinct chat prompts before a verl run."""
    import pyarrow.parquet as pq
    from transformers import AutoConfig, AutoModelForCausalLM, AutoTokenizer

    options = {"local_files_only": True, "trust_remote_code": False}
    config = AutoConfig.from_pretrained(model, **options)
    if type(config) not in AutoModelForCausalLM._model_mapping or config.is_encoder_decoder:
        raise ValueError("expected a supported text causal language model")
    tokenizer = AutoTokenizer.from_pretrained(model, **options)
    if not tokenizer.chat_template or tokenizer.eos_token_id is None:
        raise ValueError("a chat template and end token are required")
    for limit in (getattr(config, "max_position_embeddings", None), tokenizer.model_max_length):
        if type(limit) is int and limit > 0 and max_prompt + max_response > limit:
            raise ValueError("prompt and response budgets exceed the model context")

    seen = set()
    for name in ("train", "validation"):
        prompts = pq.ParquetFile(dataset / f"{name}.parquet").read(columns=["prompt"])
        for messages in prompts.column("prompt").to_pylist():
            key = tuple((turn["role"], turn["content"]) for turn in messages)
            if key in seen:
                continue
            seen.add(key)
            text = tokenizer.apply_chat_template(messages, add_generation_prompt=True, tokenize=False)
            if not all(content in text for _, content in key):
                raise ValueError("chat template drops the dispatch prompt")
            tokens = tokenizer(text, add_special_tokens=False)["input_ids"]
            if not tokens or len(tokens) > max_prompt:
                raise ValueError("invalid dispatch prompt length")
            if any(not 0 <= token < config.vocab_size for token in tokens):
                raise ValueError("prompt token outside the model vocabulary")
