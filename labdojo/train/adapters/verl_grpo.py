"""Direct verl GRPO for discrete policies. Imports are local to the optional backend."""

from importlib.metadata import PackageNotFoundError, version


def require_verl():
    try:
        installed = version("verl")
    except PackageNotFoundError:
        installed = None
    if installed != "0.10.0":
        raise RuntimeError("LabDojo Train requires verl==0.10.0. Install the train extra in a separate environment.")
    return installed


def grpo_loss(log_probs, old_log_probs, rewards, group_ids, group_size):
    """One decision per row. Groups stay intact on one rank. Never mix partial groups."""
    from collections import Counter

    import numpy as np
    import torch
    from verl.trainer.ppo.core_algos import compute_grpo_outcome_advantage, compute_policy_loss_vanilla
    from verl.workers.config.actor import ActorConfig

    counts = Counter(group_ids)
    if type(group_size) is not int or group_size < 2 or not counts or set(counts.values()) != {group_size}:
        raise ValueError("GRPO requires complete rollout groups")
    if any(x.shape != (len(group_ids), 1) for x in (log_probs, old_log_probs, rewards)):
        raise ValueError("expected one log probability and reward per action")
    if not all(torch.isfinite(x).all().item() for x in (log_probs, old_log_probs, rewards)):
        raise ValueError("non-finite policy or reward")
    mask = torch.ones_like(rewards)
    advantages, _ = compute_grpo_outcome_advantage(
        token_level_rewards=rewards.detach(), response_mask=mask, index=np.asarray(group_ids)
    )
    config = ActorConfig(strategy="fsdp", ppo_micro_batch_size_per_gpu=1, rollout_n=group_size)
    loss, _ = compute_policy_loss_vanilla(
        old_log_prob=old_log_probs.detach(), log_prob=log_probs, advantages=advantages,
        response_mask=mask, config=config,
    )
    return loss
