"""Native verl 0.10 AgentLoop for text-only dispatch episodes."""

import asyncio
from time import perf_counter
from uuid import uuid4

from verl.experimental.agent_loop.agent_loop import AgentLoopBase, AgentLoopOutput

from ..env import TrainEnv
from ..rewards import verify_reward
from .dialogue import begin, decision, feedback
from .verl_grpo import require_verl


class LabDojoAgentLoop(AgentLoopBase):
    """One Trial per rollout. Model text is data, never Python or a shell command."""

    merges_context_messages = True

    async def run(self, sampling_params, priority=0, **kwargs):
        require_verl()
        env = TrainEnv()
        try:
            spec, messages = begin(env, kwargs["raw_prompt"], kwargs["extra_info"])
            return await self._episode(env, spec, messages, sampling_params, priority)
        finally:
            env.close()

    async def _episode(self, env, spec, messages, sampling_params, priority):
        limit = int(self.rollout_config.response_length)
        if limit < 1:
            raise ValueError("response_length must be positive")
        ids = await self.ct_build_initial_tokens(messages)
        mask, logps = [], None
        metrics = {"generate_sequences": 0.0, "tool_calls": 0.0}
        calls = 0
        tools = 0
        for _ in range(spec.max_turns):
            params = dict(sampling_params)
            cap = min(192, limit - len(mask))
            params["max_tokens"] = cap
            started = perf_counter()
            out = await asyncio.wait_for(
                self.server_manager.generate(request_id=uuid4().hex, prompt_ids=ids,
                                             sampling_params=params, priority=priority),
                timeout=120,
            )
            metrics["generate_sequences"] += perf_counter() - started
            generated = out.token_ids
            if getattr(out, "stop_reason", None) == "aborted":
                raise RuntimeError("generation aborted")
            if not generated or len(generated) > cap:
                raise ValueError("invalid completion length")
            if (out.log_probs is not None and len(out.log_probs) != len(generated)) or (
                calls and (out.log_probs is None) != (logps is None)
            ):
                raise ValueError("inconsistent rollout log probabilities")
            if calls == 0 and out.log_probs is not None:
                logps = []
            calls += 1
            merged, mask, logps = await self.ct_merge_assistant_token(
                ids, generated, mask, logps, assistant_logprobs=out.log_probs
            )
            ids = merged.token_ids
            content = self.tokenizer.decode(generated, skip_special_tokens=True)
            request = decision(content) if getattr(out, "stop_reason", None) != "length" else None
            started = perf_counter()
            step = env.step(request)
            tools += int(request is not None and "action" in request)
            metrics["tool_calls"] += perf_counter() - started
            if step.terminated or step.truncated or len(mask) >= limit:
                break
            messages.append({"role": "assistant", "content": content})
            updated = [*messages, feedback(step)]
            merged, next_mask, next_logps = await self.ct_merge_context_msg(messages, updated, ids, mask, logps)
            # Never pay a reward on an observation, or include it without space
            # for a model response. A budget cut seals an unsubmitted episode.
            if len(next_mask) >= limit:
                break
            ids, mask, logps, messages = merged.token_ids, next_mask, next_logps, updated

        if (not mask or not mask[-1] or len(mask) > limit or len(ids) <= len(mask)
                or (logps is not None and len(logps) != len(mask))):
            raise ValueError("invalid generated-token alignment")
        started = perf_counter()
        grade = verify_reward(env.finish(), spec)
        metrics["compute_score"] = perf_counter() - started
        # v1 writes reward_score to the final response token. The explicit
        # reward_extra_info field prevents fallback to a generic text scorer.
        return AgentLoopOutput(
            prompt_ids=ids[:-len(mask)], response_ids=ids[-len(mask):], response_mask=mask,
            response_logprobs=logps, reward_score=float(grade["reward"]), num_turns=calls * 2,
            metrics=metrics, extra_fields={"reward_extra_info": {"model_calls": calls, "tool_calls": tools,
                       "model_tokens": sum(mask), "submitted": int(grade["status"] == "submitted")}},
        )
