"""Build a disposable, randomly initialized CPU test model from training messages only."""

import argparse
from pathlib import Path

from labdojo.train.adapters.trl_sft import _load_train_rows
from labdojo.train.traces import new_output


# The JSON variant marks only the two assistant decisions for supervision.
JSON_TEMPLATE = (
    "{% for m in messages %}"
    "{% if m.role == 'assistant' %}"
    "{{ 'assistant\\n' }}{% generation %}{{ m.content + eos_token }}{% endgeneration %}{{ '\\n' }}"
    "{% else %}{{ m.role + '\\n' + m.content + eos_token + '\\n' }}{% endif %}"
    "{% endfor %}{% if add_generation_prompt %}{{ 'assistant\\n' }}{% endif %}"
)


def build(data, out, *, source, expected=None, tools=False):
    import torch
    from tokenizers import Tokenizer, decoders, models, pre_tokenizers, trainers
    from transformers import GPT2Config, GPT2LMHeadModel, PreTrainedTokenizerFast
    from trl.chat_template_utils import qwen3_chat_template

    _, rows = _load_train_rows(data, source=source, expected=expected)
    vocab = ["<|im_end|>", "<pad>", "<|im_start|>"] if tools else ["<eos>", "<pad>"]
    engine = Tokenizer(models.BPE())
    engine.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    engine.decoder = decoders.ByteLevel()
    engine.train_from_iterator(
        (m["content"] for row in rows for m in row["messages"]),
        trainers.BpeTrainer(vocab_size=520, min_frequency=2, initial_alphabet=pre_tokenizers.ByteLevel.alphabet(),
                            special_tokens=vocab, show_progress=False),
    )
    tokenizer = PreTrainedTokenizerFast(
        tokenizer_object=engine, eos_token=vocab[0], pad_token=vocab[1],
        bos_token=vocab[-1] if tools else None, chat_template=qwen3_chat_template if tools else JSON_TEMPLATE,
    )
    torch.manual_seed(17)
    model = GPT2LMHeadModel(GPT2Config(
        vocab_size=len(tokenizer), n_positions=2048, n_layer=2, n_head=2, n_embd=48,
        bos_token_id=tokenizer.bos_token_id if tools else tokenizer.eos_token_id,
        eos_token_id=tokenizer.eos_token_id, pad_token_id=tokenizer.pad_token_id,
    ))
    root = new_output(out)
    model.save_pretrained(root)
    tokenizer.save_pretrained(root)
    print(f"Random test model with {model.num_parameters()} parameters in {root}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Original LabDojo training archive")
    parser.add_argument("--expected", help="Independently saved manifest SHA-256")
    parser.add_argument("--data", type=Path, required=True, help="Directory containing the verified train.parquet")
    parser.add_argument("--out", type=Path, required=True, help="New local model directory")
    parser.add_argument("--tools", action="store_true", help="Use the TRL native tool protocol")
    args = parser.parse_args()
    build(args.data, args.out, source=args.source, expected=args.expected, tools=args.tools)
