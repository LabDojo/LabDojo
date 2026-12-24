"""A small trainable policy with verified LabDojo outcomes and verl GRPO."""

from dataclasses import asdict, dataclass
from datetime import timedelta
from hashlib import sha256
from math import isfinite
import os
from pathlib import Path
from random import Random

from labdojo.evalkit.engine import runtime_id
from labdojo.evalkit.task import digest

from .adapters.verl_grpo import grpo_loss, require_verl
from .dispatch import INSPECT, ROUTES, dispatch_split, evaluate, features
from .env import EpisodeSpec, TrainEnv
from .rewards import verify_reward
from .sampler import sample_groups
from .traces import new_output, write_json


@dataclass(frozen=True)
class FitConfig:
    steps: int = 16
    train_size: int = 128
    validation_size: int = 64
    batch_size: int = 8
    group_size: int = 4
    learning_rate: float = 0.03
    seed: int = 17
    device: str = "cpu"

    def validate(self, world):
        if self.device not in ("cpu", "cuda"):
            raise ValueError("device must be cpu or cuda")
        for value in (self.steps, self.train_size, self.validation_size, self.batch_size, self.group_size, world):
            if type(value) is not int or value < 1:
                raise ValueError("steps, sizes and world size must be positive integers")
        if self.group_size < 2 or self.batch_size > self.train_size or self.batch_size % world:
            raise ValueError("need groups of at least 2 and a batch divisible by WORLD_SIZE within train_size")
        if type(self.seed) is not int or not 0 <= self.seed < 2**63:
            raise ValueError("invalid seed")
        if type(self.learning_rate) not in (float, int) or not isfinite(self.learning_rate) or self.learning_rate <= 0:
            raise ValueError("invalid learning rate")


def _model():
    from torch import nn

    # Shared route scorer. It sees individual timings, never totals or the correct label.
    model = nn.Sequential(nn.Linear(3, 16), nn.Tanh(), nn.Linear(16, 1, bias=False))
    nn.init.zeros_(model[-1].weight)
    return model


def _logits(policy, rows):
    import torch

    inputs = torch.tensor(rows, dtype=torch.float32, device=next(policy.parameters()).device)
    return policy(inputs / 30.0).squeeze(-1)


def _choose(policy):
    import torch

    @torch.no_grad()
    def choose(row):
        return ROUTES[_logits(policy, [row]).argmax().item()]

    return choose


def _step(policy, optimizer, members, group_size):
    import torch

    envs, rows = [], []
    try:
        for member in members:
            env = TrainEnv()
            envs.append(env)
            env.reset(EpisodeSpec("dispatch", member.seed))
            rows.append(features(env.step(INSPECT).view))
        # A fixed observation action, followed by a model-sampled routing decision.
        logits = _logits(policy, rows)
        # Keep the same independent CPU RNG stream per rollout across devices.
        probs = logits.detach().softmax(-1).cpu()
        choices = [torch.multinomial(p, 1, generator=torch.Generator().manual_seed(m.policy_seed)).item()
                   for p, m in zip(probs, members, strict=True)]
        outcomes = []
        for env, member, choice in zip(envs, members, choices, strict=True):
            end = env.step({"submit": {"route": ROUTES[choice]}})
            if not end.terminated:
                raise RuntimeError("dispatch ended without submission")
            grade = verify_reward(env.finish(), EpisodeSpec("dispatch", member.seed))
            outcomes.append(grade["reward"])
    finally:
        for env in envs:
            env.close()

    # The first GRPO epoch uses the same policy that just sampled the actions.
    # Detach the behavior scores only. The current scores must retain gradients.
    indices = torch.tensor(choices, device=logits.device)
    logp = logits.log_softmax(-1).gather(1, indices[:, None])
    rewards = torch.tensor(outcomes, dtype=torch.float32, device=logits.device)[:, None]
    loss = grpo_loss(logp, logp.detach(), rewards, [m.group_id for m in members], group_size)
    optimizer.zero_grad(set_to_none=True)
    loss.backward()
    norm = torch.nn.utils.clip_grad_norm_(policy.parameters(), 1.0, error_if_nonfinite=True)
    if norm.item() > 0:
        optimizer.step()
    uniform = sum(len(set(outcomes[i:i + group_size])) == 1 for i in range(0, len(outcomes), group_size))
    return sum(outcomes), uniform, norm.item()


def _weights_id(module):
    h = sha256()
    for name, tensor in module.state_dict().items():
        h.update(name.encode())
        h.update(tensor.detach().cpu().contiguous().numpy().tobytes())
    return h.hexdigest()


def fit(config: FitConfig, out):
    """Train the tiny policy on CPU or CUDA, using one torchrun rank per device."""
    backend = require_verl()
    import torch
    import torch.distributed as dist
    from torch.nn.parallel import DistributedDataParallel

    world = int(os.environ.get("WORLD_SIZE", "1"))
    config.validate(world)
    torch.set_num_threads(1)
    cuda = config.device == "cuda"
    device = torch.device("cpu")
    collective = "nccl" if cuda else "gloo"
    if cuda:
        if not torch.cuda.is_available():
            raise RuntimeError("--device cuda requires a CUDA device")
        if world > 1 and ("LOCAL_RANK" not in os.environ or not dist.is_nccl_available()):
            raise RuntimeError("distributed CUDA training requires torchrun and NCCL")
        index = int(os.environ.get("LOCAL_RANK", "0"))
        if not 0 <= index < torch.cuda.device_count():
            raise ValueError("LOCAL_RANK must select a visible CUDA device")
        device = torch.device("cuda", index)
        torch.cuda.set_device(device)
        # Bound PyTorch allocations for this tiny demonstration on shared machines.
        torch.cuda.set_per_process_memory_fraction(0.02, device)
    if world > 1:
        dist.init_process_group(collective, timeout=timedelta(seconds=120))
    try:
        rank = dist.get_rank() if world > 1 else 0
        root = Path(out)
        if rank == 0:
            new_output(root)
        if world > 1:
            dist.barrier()
        split = dispatch_split(config.train_size, config.validation_size, seed=config.seed)
        torch.manual_seed(config.seed)
        model = _model().to(device)
        policy = DistributedDataParallel(model, device_ids=[device.index] if cuda else None) if world > 1 else model
        initial = _weights_id(model)
        if rank == 0:
            before = evaluate(split.validation, _choose(model))
        optimizer = torch.optim.AdamW(policy.parameters(), lr=config.learning_rate, weight_decay=0.0)
        rng = Random(config.seed)
        # A logical update number keeps the draws aligned across rank layouts.
        # Tiny differences in reduction order must not re-seed the next rollout.
        run_id = digest([initial, config.seed, config.learning_rate, config.batch_size, split.train])
        steps = []
        for index in range(config.steps):
            global_batch = rng.sample(split.train, config.batch_size)
            local_seeds = global_batch[rank::world]
            members = sample_groups(local_seeds, task="dispatch", group_size=config.group_size,
                                    sampling_seed=config.seed + index, policy_version=f"{run_id}:{index}")
            passed, uniform, grad_norm = _step(policy, optimizer, members, config.group_size)
            counts = torch.tensor([passed, uniform], dtype=torch.long, device=device)
            if world > 1:
                dist.all_reduce(counts)
            steps.append({"step": index + 1, "passed": counts[0].item(), "uniform_groups": counts[1].item(),
                          "grad_norm": grad_norm, "batch_sha256": digest(global_batch)})
        final = _weights_id(model)
        if final == initial:
            raise RuntimeError("no policy update, inspect uniform groups or increase batch size")
        if world > 1:
            hashes = [None] * world
            dist.all_gather_object(hashes, final)
            if len(set(hashes)) != 1:
                raise RuntimeError("distributed policies diverged")
        if rank != 0:
            return None
        from safetensors.torch import load_file, save_file

        checkpoint = root / "policy.safetensors"
        save_file({name: value.cpu() for name, value in model.state_dict().items()}, checkpoint)
        restored = _model()
        restored.load_state_dict(load_file(checkpoint))
        restored.eval()
        if _weights_id(restored) != final:
            raise RuntimeError("checkpoint did not reproduce the updated parameters")
        report = {
            "format": "labdojo.train.dispatch-grpo.v1", "config": asdict(config),
            "runtime": runtime_id(), "torch": str(torch.__version__), "verl": backend,
            "world_size": world, "distributed_backend": collective if world > 1 else None,
            "device": config.device, "rank_agreement": True if world > 1 else None,
            "accelerator_name": torch.cuda.get_device_name(device) if cuda else None,
            "peak_allocated_bytes": torch.cuda.max_memory_allocated(device) if cuda else None,
            "before_sha256": initial, "after_sha256": final, "split_sha256": digest(asdict(split)),
            "policy_run_id": run_id, "train_groups": config.steps * config.batch_size,
            "uniform_groups": sum(s["uniform_groups"] for s in steps),
            "train_rollouts": config.steps * config.batch_size * config.group_size,
            "updated_steps": sum(s["grad_norm"] > 0 for s in steps),
            "before": before, "after_reload": evaluate(split.validation, _choose(restored)),
            "fixed": evaluate(split.validation, lambda row: "A"),
            "reference": evaluate(split.validation, None), "history": steps,
        }
        write_json(root / "report.json", report)
        return report
    finally:
        if world > 1:
            dist.destroy_process_group()
