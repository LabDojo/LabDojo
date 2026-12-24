"""Native TRL SFT on verified dispatch examples. Opt into training with --run."""

import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from labdojo.train.adapters.trl_env import tool_examples
from labdojo.train.adapters.trl_sft import (
    _check_new_output, _load_train_rows, _model_max_positions, _validate_model_dir,
    _verify_masks_and_lengths, require_trl,
)


def _weights_sha256(model):
    import torch
    digest = sha256()
    for name, tensor in model.state_dict().items():
        digest.update(name.encode("utf-8"))
        digest.update(tensor.detach().cpu().contiguous().reshape(-1).view(torch.uint8).numpy().tobytes())
    return digest.hexdigest()


def _verify_prepared_trainer(trainer, expected):
    prepared = trainer.train_dataset
    if len(prepared) != len(expected):
        raise RuntimeError(
            f"SFTTrainer prepared {len(prepared)} rows, expected {len(expected)} without drops"
        )
    for index, exp in enumerate(expected):
        row = prepared[index]
        if list(row["input_ids"]) != exp["input_ids"] or list(row["labels"]) != exp["labels"]:
            raise RuntimeError(f"SFTTrainer prepared row {index} diverged from verified assistant-only mask")

    first_batch = next(iter(trainer.get_train_dataloader()))
    batch_labels = first_batch["labels"]
    if (batch_labels != -100).sum().item() <= 0:
        raise RuntimeError("first collated training batch has no supervised assistant tokens")


def _validate_hyperparams(max_length, max_steps, batch_size, grad_accum, learning_rate, seed):
    for label, value in (
        ("max_length", max_length),
        ("max_steps", max_steps),
        ("batch_size", batch_size),
        ("grad_accum", grad_accum),
    ):
        if type(value) is not int or value < 1:
            raise ValueError(f"{label} must be a positive integer")
    if type(seed) is not int or seed < 0:
        raise ValueError("seed must be a nonnegative integer")
    if type(learning_rate) not in (int, float) or not math.isfinite(learning_rate) or learning_rate <= 0:
        raise ValueError("learning_rate must be a positive finite number")


def run_sft(
    *,
    source,
    data_dir,
    model_dir,
    out_dir,
    expected_digest=None,
    run=False,
    tools=False,
    max_length=2048,
    max_steps=1,
    batch_size=1,
    grad_accum=1,
    learning_rate=1e-4,
    seed=17,
):
    """Preflight dispatch SFT inputs and optionally run native TRL SFTTrainer on CPU."""
    _validate_hyperparams(max_length, max_steps, batch_size, grad_accum, learning_rate, seed)
    if type(run) is not bool or type(tools) is not bool:
        raise ValueError("run and tools must be booleans")

    trl_version = require_trl()
    checked_out = _check_new_output(out_dir)
    checked_model = _validate_model_dir(model_dir)
    train_file, rows = _load_train_rows(data_dir, source=source, expected=expected_digest)

    from datasets import Dataset
    import torch
    from transformers import AutoConfig, AutoModelForCausalLM, AutoTokenizer
    from trl import SFTConfig, SFTTrainer
    from trl.chat_template_utils import get_training_chat_template

    config = AutoConfig.from_pretrained(
        str(checked_model), local_files_only=True, trust_remote_code=False
    )
    if type(config) not in AutoModelForCausalLM._model_mapping or config.is_encoder_decoder:
        raise ValueError("expected a supported text causal language model")
    tokenizer = AutoTokenizer.from_pretrained(
        str(checked_model), local_files_only=True, trust_remote_code=False
    )
    if not getattr(tokenizer, "chat_template", None):
        raise ValueError("local chat tokenizer must define a chat_template")
    if tokenizer.eos_token is None:
        raise ValueError("local chat tokenizer must define eos_token")
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    if tools:
        from trl.chat_template_utils import add_response_schema
        if not getattr(tokenizer, "response_template", None) and not getattr(tokenizer, "response_schema", None):
            tokenizer = add_response_schema(tokenizer)
        rows = tool_examples(rows)
    training_chat_template = get_training_chat_template(tokenizer, require_prefix_preservation=tools)
    model_max_pos = _model_max_positions(config)
    expected, token_stats = _verify_masks_and_lengths(
        rows, tokenizer, training_chat_template, max_length, model_max_pos
    )

    if any(not 0 <= token < config.vocab_size for example in expected for token in example["input_ids"]):
        raise ValueError("training token outside the model vocabulary")

    summary = {
        "mode": "run" if run else "preflight",
        "executed": run,
        "protocol": "tools" if tools else "json",
        "trl_version": trl_version,
        "device": "cpu",
        "data_file": str(train_file),
        "model_dir": str(checked_model),
        "output_dir": str(checked_out),
        "examples": len(rows),
        "max_length": max_length,
        "model_max_positions": model_max_pos,
        "max_seq_len": token_stats["max_seq_len"],
        "total_tokens": token_stats["total_tokens"],
        "supervised_tokens": token_stats["supervised_tokens"],
        "assistant_only_loss": True,
        "max_steps": max_steps,
        "batch_size": batch_size,
        "grad_accum": grad_accum,
        "learning_rate": learning_rate,
        "seed": seed,
    }
    if not run:
        return summary

    torch.set_num_threads(1)
    torch.manual_seed(seed)
    model = AutoModelForCausalLM.from_pretrained(
        str(checked_model), local_files_only=True, trust_remote_code=False, use_safetensors=True,
    )
    before_sha256 = _weights_sha256(model)

    checked_out.mkdir(mode=0o700, parents=True, exist_ok=False)
    (checked_out / ".gitignore").write_text("*\n", encoding="ascii")

    dataset = Dataset.from_list(rows)
    sft_config = SFTConfig(
        output_dir=str(checked_out),
        use_cpu=True,
        bf16=False,
        fp16=False,
        assistant_only_loss=True,
        packing=False,
        max_length=max_length,
        truncation_mode="keep_start",
        shuffle_dataset=False,
        per_device_train_batch_size=batch_size,
        gradient_accumulation_steps=grad_accum,
        learning_rate=learning_rate,
        max_steps=max_steps,
        logging_steps=1,
        save_strategy="no",
        eval_strategy="no",
        report_to="none",
        gradient_checkpointing=False,
        dataloader_num_workers=0,
        dataloader_pin_memory=False,
        seed=seed,
        data_seed=seed,
        trust_remote_code=False,
    )
    trainer = SFTTrainer(
        model=model,
        args=sft_config,
        train_dataset=dataset,
        processing_class=tokenizer,
    )
    _verify_prepared_trainer(trainer, expected)

    result = trainer.train()
    loss_value = float(result.training_loss)
    if not math.isfinite(loss_value):
        raise RuntimeError(f"non-finite training loss: {loss_value}")

    after_sha256 = _weights_sha256(model)
    if after_sha256 == before_sha256:
        raise RuntimeError("SFTTrainer completed without updating model weights")

    trainer.save_state()
    trainer.save_model(str(checked_out))
    tokenizer.save_pretrained(str(checked_out))

    summary.update(
        global_step=int(result.global_step),
        training_loss=loss_value,
        before_sha256=before_sha256,
        after_sha256=after_sha256,
    )
    (checked_out / "sft_report.json").write_text(
        json.dumps(summary, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return summary


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, help="Original LabDojo training archive")
    parser.add_argument("--expected", help="Independently saved manifest SHA-256")
    parser.add_argument("--data", required=True, help="Local DATA_DIR containing train.parquet")
    parser.add_argument("--model", required=True, help="Local trusted chat model directory")
    parser.add_argument("--out", required=True, help="New output directory path")
    parser.add_argument("--tools", action="store_true", help="Use the tool-call format of the TRL GRPO example")
    parser.add_argument("--run", action="store_true", help="Execute CPU SFT training (default: preflight only)")
    parser.add_argument("--max-length", type=int, default=2048, help="Maximum allowed token length (no truncation)")
    parser.add_argument("--max-steps", type=int, default=1, help="Number of optimizer steps when --run is set")
    parser.add_argument("--batch-size", type=int, default=1, help="Per-device train batch size")
    parser.add_argument("--grad-accum", type=int, default=1, help="Gradient accumulation steps")
    parser.add_argument("--learning-rate", type=float, default=1e-4, help="AdamW learning rate")
    parser.add_argument("--seed", type=int, default=17, help="Random seed")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    os.environ["HF_HUB_OFFLINE"] = os.environ["HF_DATASETS_OFFLINE"] = "1"
    os.environ["TOKENIZERS_PARALLELISM"] = "false"
    report = run_sft(
        source=args.source,
        expected_digest=args.expected,
        data_dir=args.data,
        model_dir=args.model,
        out_dir=args.out,
        run=args.run,
        tools=args.tools,
        max_length=args.max_length,
        max_steps=args.max_steps,
        batch_size=args.batch_size,
        grad_accum=args.grad_accum,
        learning_rate=args.learning_rate,
        seed=args.seed,
    )
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
