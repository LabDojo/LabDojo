# Build an evaluation with LabDojo

[中文](README.zh.md) · Evaluation Protocol v0.1

Write a task, run your own agent, then replay its trial to check the result. The four teaching examples demonstrate the evaluation process. They carry no official benchmark scores or evidence of agreement with physical instruments.

## 1. Task and budget

Use Python 3.11 or later. Install the supplied wheel or run `python -m pip install .` in the Research Preview directory containing `pyproject.toml`. Standalone evaluation requires only Python. Start in an empty working directory. Use a new output directory for each run.

```sh
labdojo eval list
labdojo eval init scale --example balance
labdojo eval check scale --lang en
labdojo eval run scale --out run-11 --lang en --seed 11
labdojo eval verify run-11
```

The reference policy reads 100 mg and reports an offset of 0 mg. Expect `strict_pass=true` and `score=1`, with one action, one read and two simulated seconds. Choose another template with `--example`.

| Template | Task | Requirements |
| --- | --- | --- |
| `balance` | Diagnose the offset on a synthetic balance | Weigh at least once and report the correct offset |
| `colorimeter` | Estimate inert dye concentration using the LabDojo simulated plate reader | Obtain valid readings for all three wells and stay within 0.008 mM |
| `reader` | Repeat two reads on the Calibrate dye workcell | Complete both jobs and report mean blank-corrected absorbance within 0.0001 OD |
| `queue` | Route two empty carriers on a synthetic serial line | Inspect first, calibrate when needed, meet both deadlines and report actual completion times |

The runner reads four files. `task.toml` defines `[task]`, `[budget]` and optional public `[parameters]`. Write the prompt in `instruction.md` and optionally provide `instruction.zh.md`. The host runs the logic and grader in `task.py`. Adjacent files stay out of the snapshot. Pick one submission type from `state`, `claim`, `diagnosis`, `prediction` and `method`. Authors define the answer format, evidence requirements and grading rules, including any held-out checks needed for a method.

All stages share one state and one budget. Set three positive integers in `[budget]`. Use `actions` for accepted operations, `time_s` for simulated seconds and `wall_s` for real seconds since launch, including pauses. Add nonnegative integer counters such as `reads` and `tips`. Override limits at launch with repeated `--limit NAME=INTEGER` flags. The host checks all costs together. A rejected action leaves the state and counters unchanged and reveals no new observation. You can still try a cheaper action. The wall clock continues to run.

### Use a calibration profile

Compare two timing settings on the same simulated dye plate. Calibrate fits a duration to synthetic logs and compares errors on held-out batches. Eval passes the profile to Sim, which checks the layout, device, read mode and baseline before applying it to this run.

```sh
labdojo calibrate demo --out reader-demo
labdojo calibrate verify reader-demo/profile.json reader-demo/train.json reader-demo/holdout.json
labdojo eval init reader-task --example reader
labdojo eval check reader-task --profile reader-demo/profile.json
labdojo eval run reader-task --seed 11 --out baseline
labdojo eval run reader-task --seed 11 --profile reader-demo/profile.json --out calibrated
labdojo eval verify calibrated
```

The two jobs take 10 seconds by default and 11 seconds with the profile. Repeat both runs in fresh directories with `--limit time_s=10`. The default run finishes exactly on budget. The second calibrated job is rejected and usage stays at 5.5 seconds. Plate preparation and loading precede the timed task. The original `colorimeter` uses a separate reader at 8 seconds per job.

Use `--profile FILE` with `check`, `open`, `run` or `export-harbor`. Currently a task must opt into fixed-duration absorbance reads with `labdojo.reader-profile.v1`. File and device checks cannot establish accuracy on physical instruments. Review the held-out errors from `calibrate verify` before using a local fit.

The host freezes the configuration under `identity.profile` in `record.json`. Reports include `profile_schema`, `profile_source` and the SHA-256 of canonical JSON in `profile_sha256`. Resume and replay use that snapshot even if the file is gone. Keep the original runtime and a separate copy of the trial digest. Agents observe ordinary receipts and costs. Harbor keeps the profile in the simulation service.

### Write a custom task

Run `labdojo eval init my-scale`. To require two consistent measurements, replace `grade` in the new `task.py` with the function below. Change `if not view["events"]:` in `reference` to `if len(view["events"]) < 2:`. Update both instructions, the task ID and the version to describe the new evidence requirement.

```python
def grade(state, events, answer):
    readings = [e["observation"]["reading_mg"] for e in events]
    evidence = len(readings) == 2 and readings[0] == readings[1]
    offset = answer.get("offset_mg")
    passed = (evidence and set(answer) == {"offset_mg"}
              and type(offset) is int and offset == state["offset"])
    return {"passed": passed, "score": int(passed), "details": {"evidence": evidence}}
```

```sh
labdojo eval check my-scale --trust-task my-scale
labdojo eval run my-scale --trust-task my-scale --out custom-11 --seed 11
labdojo eval verify custom-11 --trust-task my-scale
```

Review the task first. `--trust-task DIR` runs Python from that directory with your account's permissions. Only point it at a reviewed local original. Never grant trust to an unknown archive. For a custom grader, verification needs an exact copy of the original files. Keep old versions. `check` validates configuration and constructs the initial state. Test grading with positive and negative cases.

| Author function | Contract |
| --- | --- |
| `start(seed, parameters)` | Return initial state. Derive randomness from the seed. Keep private values in state. |
| `start_with_profile(seed, parameters, profile)` | Optional. The host supplies a parsed `ReaderProfile`. Construct and check the workcell with `load_workcell(workcell_factory=profile.build)`. Keep `profile.as_dict()` in private state for reconstruction. See the [reader example](examples/reader/task.py). |
| `step(state, action)` | Return new state, a public observation object and a cost object. The input state is a copy. Raise `ValueError` for invalid actions. The host charges one action on acceptance. `time_s` accepts finite nonnegative fractional seconds. The host sums the decimal values before comparing them with the limit. Other charges are nonnegative integers. |
| `grade(state, events, answer)` | Runs after submission. Return a Boolean `passed`, numeric `score` from 0 to 1 and a `details` object. Check evidence against the accepted events. |
| `reference(view)` | Optional policy. Return the next decision from the public view for the default runner and Harbor oracle. |

Use finite JSON values and string keys. Replay calls these functions again. Avoid system time, global randomness and external writes. The record stores the task files. Keep any other dependencies separately. The Harbor image provides the Python 3.13 standard library and the public LabDojo runtime.

## 2. Actions and submissions

```sh
labdojo eval open scale --out manual --seed 11 --lang en --limit reads=1
labdojo eval task --run manual
labdojo eval act '{"command":"weigh"}' --run manual --id first
labdojo eval stage report --run manual --id next
labdojo eval resume --run manual
labdojo eval budget --run manual
labdojo eval submit '{"offset_mg":0}' --run manual --id final
labdojo eval verify manual
```

Repeat the same `--id` and content to retrieve the original receipt. Use a new ID for different content. `stage` marks a phase, `resume` restores the current public view and `submit` seals the answer. For `act` and `submit`, pass JSON, `@file` or `-` for stdin.

For a fixed script, save one decision per line in `plan.jsonl` and run `labdojo eval run scale --actions plan.jsonl --seed 11 --out scripted`.

```jsonl
{"action":{"command":"weigh"}}
{"submit":{"offset_mg":0}}
```

To act on feedback, save this as `agent.py`.

```python
import json, sys
view = json.load(sys.stdin)
if not view["events"]:
    decision = {"action": {"command": "weigh"}}
else:
    reading = view["events"][0]["observation"]["reading_mg"]
    decision = {"submit": {"offset_mg": reading - view["parameters"]["weight_mg"]}}
print(json.dumps(decision))
```

```sh
labdojo eval run scale --out agent-run --seed 18 --agent-command "python agent.py" --model demo/v1 --limit model_calls=2
```

Each turn starts the trusted command once. Standard input contains instructions, public parameters, accepted events, budget, stage and the previous receipt in `previous`. Write a single `action`, `stage` or `submit` decision to stdout. The host checks the budget before launch. It increments `model_calls` after the process starts and before sending input. A failed launch costs nothing. A process that starts and then fails or times out still counts. On macOS and Linux, a timeout stops the adapter's process group. Keep workers in that group and make one model request per invocation. The operator supplies the model label. This example uses a script and makes no paid requests. Local commands can access your files. Use an isolated environment for untrusted agents.

## 3. Verification and Harbor

`verify` replays the frozen task from its seed and checks receipts, recorded timing, final state digest, budget and score. Use `--expected` with a previously saved digest from a trusted location. An embedded digest alone cannot establish provenance. Keep the original installation. The host's `record.json` includes the seed and grader code. Protect this file.

Install Harbor and Docker to isolate an agent. These commands were tested with Harbor 0.26.0. The first build needs the base image.

```sh
labdojo eval export-harbor scale --out scale-harbor --seed 11 --lang en
harbor run -p ./scale-harbor -a oracle -e docker --jobs-dir ./jobs --job-name scale-test
labdojo eval verify ./jobs/scale-test/*/verifier
```

The export contains a verifier credential, grader code and an optional reference solution. Its `.gitignore` excludes all contents by default. Keep the directory on the host. Never force-add it to Git or share it with an agent. The unprivileged user in `main` runs `labdojo eval task`, `act`, `budget`, `stage`, `resume` and `submit` without `--run`. The separate service handles task state and grading. The verifier requests a replay and saves `record.json` and `reward.json`. A task with `reference` also gets an `oracle` that repeats the reference actions for the exported seed. When switching to a real agent, pass the actual model version via `--model` at export. The host cannot count model calls made by Harbor, so export rejects `model_calls`.

To automatically compare the local and Docker records for an example, run this optional test. It checks the agent, observations, answer, final state, costs and scores. Wall time can differ.

```sh
python -m labdojo.tests.validate_evalkit --harbor harbor --out paired --example queue
```

## 4. Metrics

```sh
labdojo eval run scale --out run-18 --lang en --seed 18
labdojo eval metrics run-11 run-18
```

Pool trials with matching profile digest (or all defaults), task snapshot, runtime, language, budget settings, runner and model label. Each seed counts once. `pass_rate` measures strict passes and `mean_score` averages the scores. Wrong answers, timeouts and missing submissions count in the denominator. Investigate open records, version mismatches, failed replay and adapter errors before reporting. Once an agent has stopped without submitting, the host can seal the trial with `verify --finish`. Exit code zero means the command succeeded. Inspect `strict_pass` to see whether the agent passed.
