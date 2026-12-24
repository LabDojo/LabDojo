"""Run native TRL 1.20.0 GRPO for synthetic LabDojo dispatch on a local chat model.

From the repository root, use python -m examples.trl.grpo with --model and
--output. Pass --run to run optimization and save the resulting model.
"""

import argparse
from contextlib import nullcontext
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from labdojo.train.demonstrations import DataPlan, training_plan
from labdojo.train.traces import new_output
from labdojo.train.adapters.trl_env import LabDojoEnv, TOOL_ITERATIONS, dispatch_rows
from labdojo.train.adapters.trl_sft import _model_max_positions, _validate_model_dir


def build_trainer(
    model, tokenizer, *, output_dir, max_steps=1, train_size=32, validation_size=8, seed=17,
    max_completion_length=1024, temperature=1.0,
):
    """Construct a CPU trainer using one row per scenario and two rollouts per group."""
    from datasets import Dataset
    from trl import GRPOConfig, GRPOTrainer, __version__

    if __version__ != "1.20.0":
        raise RuntimeError("this example requires TRL 1.20.0")

    rows = dispatch_rows(train_size, validation_size, seed=seed)
    # TRL forwards every row column to reset and samples both completions from the same row.
    args = GRPOConfig(
        output_dir=str(output_dir), max_steps=max_steps, seed=seed,
        per_device_train_batch_size=2, per_device_eval_batch_size=2, num_generations=2,
        remove_unused_columns=False, max_completion_length=max_completion_length, temperature=temperature,
        max_tool_calling_iterations=TOOL_ITERATIONS,
        use_cpu=True, use_vllm=False, bf16=False, fp16=False, gradient_checkpointing=False,
        eval_strategy="no", save_strategy="no", logging_steps=1, report_to=[], disable_tqdm=True,
        log_completions=False, push_to_hub=False,
    )
    trainer = GRPOTrainer(
        model=model, args=args, processing_class=tokenizer, environment_factory=LabDojoEnv,
        train_dataset=Dataset.from_list(rows["train"]), eval_dataset=Dataset.from_list(rows["validation"]),
    )

    # TRL appends the public reset text before applying the tool-aware chat template.
    limits = (_model_max_positions(model.config), tokenizer.model_max_length)
    limit = min((n for n in limits if type(n) is int and n > 0), default=None)
    if limit is not None:
        env = LabDojoEnv()
        prompts = {row["prompt"][-1]["content"] + env.reset(**row)
                   for partition in rows.values() for row in partition}
        for content in prompts:
            rendered = tokenizer.apply_chat_template(
                [{"role": "user", "content": content}], tools=trainer.tools,
                chat_template=trainer.chat_template, add_generation_prompt=True, tokenize=True,
                return_dict=True, **trainer.chat_template_kwargs,
            )
            if len(rendered["input_ids"]) + max_completion_length > limit:
                raise ValueError("prompt and completion budget exceed the model context")
    return trainer


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path, help="Trusted local tool-calling chat model directory")
    parser.add_argument("--output", required=True, type=Path, help="Local trainer output directory")
    parser.add_argument("--max-steps", type=int, default=1)
    parser.add_argument("--temperature", type=float, default=1.0)
    parser.add_argument("--max-completion-length", type=int, default=1024)
    parser.add_argument("--source", type=Path, help="Verified local LabDojo demonstration archive")
    parser.add_argument("--expected", help="Independently saved manifest SHA-256 for --source")
    parser.add_argument("--train-size", type=int)
    parser.add_argument("--validation-size", type=int)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--evaluate", action="store_true", help="Evaluate the high-delay split with TRL")
    parser.add_argument("--run", "--train", action="store_true", help="Run the CPU optimizer after constructing the trainer")
    args = parser.parse_args(argv)
    if not args.model.is_dir():
        parser.error("--model must be an existing local directory")
    if min(args.max_steps, args.max_completion_length) < 1:
        parser.error("expected positive steps and token limit")
    custom = {k: vars(args)[k] for k in ("train_size", "validation_size", "seed") if vars(args)[k] is not None}
    try:
        plan, _ = training_plan(args.source, args.expected, plan=DataPlan(**custom) if custom else None)
        if args.source is None:
            plan.split()
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    if not math.isfinite(args.temperature) or args.temperature <= 0:
        parser.error("--temperature must be finite and positive")
    if args.output.exists() or args.output.is_symlink():
        parser.error("--output must be a new directory")

    os.environ["HF_HUB_OFFLINE"] = os.environ["HF_DATASETS_OFFLINE"] = "1"
    from transformers import AutoModelForCausalLM, AutoTokenizer

    model_dir = _validate_model_dir(args.model).resolve()
    tokenizer = AutoTokenizer.from_pretrained(model_dir, local_files_only=True, trust_remote_code=False)
    model = AutoModelForCausalLM.from_pretrained(
        model_dir, local_files_only=True, trust_remote_code=False, use_safetensors=True,
    )
    if args.run:
        new_output(args.output)
    # TrainingArguments may create the output directory even before train().
    destination = nullcontext(args.output) if args.run else TemporaryDirectory()
    with destination as work:
        trainer = build_trainer(
            model, tokenizer, output_dir=work, max_steps=args.max_steps, train_size=plan.train_size,
            validation_size=plan.validation_size, seed=plan.seed, max_completion_length=args.max_completion_length,
            temperature=args.temperature,
        )
        if args.run:
            trainer.train()
            trainer.save_state()
            trainer.save_model(str(args.output))
            if not any(float(row.get("grad_norm", 0)) > 0 for row in trainer.state.log_history):
                print("No nonzero gradient recorded. Check tool calls and within-group reward variation.")
        if args.evaluate:
            metrics = trainer.evaluate()
            print(json.dumps(metrics, allow_nan=False, sort_keys=True))
        elif not args.run:
            print(f"Ready: {len(trainer.train_dataset)} training and {len(trainer.eval_dataset)} validation scenarios")


if __name__ == "__main__":
    main()
