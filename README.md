<p align="right"><a href="README.zh.md"><img src="assets/lang-zh.svg" alt="简体中文" width="108" height="30"></a></p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/labdojo-lockup-light.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/labdojo-lockup.png">
    <img alt="LabDojo" src="assets/labdojo-lockup.png" width="360">
  </picture>
</p>

<h3 align="center">Foundry-scale wet lab simulation for AI agent training and evaluation</h3>

<p align="center">
  <a href="https://labdojo.ziran.science/"><img src="https://img.shields.io/badge/Website-labdojo.ziran.science-2658b8?style=flat-square" alt="Website"></a>
  <a href="https://labdojo.ziran.science/replays.html"><img src="https://img.shields.io/badge/3D_Replays-Interactive_Demo-0d7a6d?style=flat-square" alt="Interactive Replays"></a>
  <a href="https://labdojo.ziran.science/docs/"><img src="https://img.shields.io/badge/Docs-EN_%2F_%E4%B8%AD%E6%96%87-334155?style=flat-square" alt="Documentation"></a>
  <img src="https://img.shields.io/badge/Technical_Report-Coming_Soon-b45309?style=flat-square" alt="Technical Report Coming Soon">
  <a href="#quick-start"><img src="https://img.shields.io/badge/Code-v0.4.0_Research_Preview-2658b8?style=flat-square" alt="Code v0.4.0 Research Preview"></a>
</p>

[![LabDojo instrument wall with individual instruments, robotic workcells and automated lines](assets/screenshots/instrument-wall.png)](https://labdojo.ziran.science/)

https://github.com/user-attachments/assets/f7ccd4ff-28c4-4afc-94f2-8a5edf5fd50b

The Foundry One sequence shows a scripted orchestration prototype. The microscopic scenes illustrate changes in sample state. For a recorded run, [open an interactive replay](https://labdojo.ziran.science/#replay-entries).

## News

- **[Dec. 29, 2026]** · **[LabDojo v0.4.0 Research Preview](https://github.com/LabDojo/LabDojo/releases/tag/v0.4.0)** introduces [LabDojo Validate](#validate-a-scheduler) to compare schedulers under the same simulated faults. The CLI now keeps [LabWorld sessions](#run-a-local-labworld-session) across commands. Reuse [one task](labdojo/evalkit/README.md#world-task) for evaluation, Harbor export, training rollouts, and verified demonstrations.
- **[Dec. 25, 2026]** · **LabDojo v0.3.0 Research Preview** introduces [LabDojo Data](https://labdojo.ziran.science/docs/guides/train/#demonstrations-and-splits-with-labdojo-data) and [LabDojo Train](#train-a-route-policy). Generate and verify agent demonstrations, and train agents with supervised fine-tuning (SFT) and reinforcement learning (RL) using [TRL or verl](https://labdojo.ziran.science/docs/guides/train/).
- **[Dec. 22, 2026]** · Released **LabDojo Eval** in v0.2.0. [Build and run custom wet lab evaluations](#evaluate-an-agent) for AI agents with shared resource budgets, reproducible scoring, and Harbor integration.
- **[Dec. 22, 2026]** · Released the first preview of **LabDojo Calibrate**. Fit plate reader timing to your own logs or [try the offline demo](#calibrate-a-reader-timer) with synthetic data.
- **[Dec. 15, 2026]** · **LabDojo v0.1.0 Research Preview** includes the simulator source, CLI, Python API, and bilingual 3D panel. [Quick start](https://github.com/LabDojo/LabDojo#quick-start) · [Interactive demos](https://labdojo.ziran.science/#replay-entries) · [Documentation](https://labdojo.ziran.science/docs/)
- **[Dec. 14, 2026]** · Released the [LabDojo public preview](https://labdojo.ziran.science/) with a 3D instrument catalog, automated workcells, and developer documentation in English and Chinese.

## Overview

**LabDojo** provides foundry-scale wet lab simulation for AI agent training and evaluation. Agents operate virtual instruments and robotic transport systems through the CLI. They use instrument readings and fault reports to adjust their plans as the simulation clock advances.

LabDojo tracks samples across instruments in a shared `LabWorld`. Samples continue to change while an agent waits. The simulator keeps the underlying sample state separate from the observations returned to the agent.

### At a Glance

| Dimension | Public Scope |
| --- | --- |
| **Lab Assets** | **98** instruments and transport platforms across analytical, protein, liquid handling, plate processing, nucleic acid, cell assay, and robotic automation |
| **Sample Components** | **326** modeled sample components with composition dynamics and well-level provenance lineage |
| **Instrument Actions** | **554** registered `official_ops` CLI actions across **83** instruments with vendor-grounded procedures |
| **Workcells & Lines** | **12** 3D workcells and biofoundry lines, from single screening cells to the four-zone **Foundry One** planar-maglev hall |

## Key Capabilities

- **A shared simulation clock** keeps instruments, liquid handlers, rail-mounted arms and planar-maglev movers in sync as they work with the same containers in `LabWorld`.
- **Sample tracking** follows volumes, concentrations, physical changes and well-level lineage through pipetting, shaking, centrifugation, sealing, peeling, temperature control, imaging and optical measurements.
- **Instrument models and 3D workcells** let agents run calibration and interlock procedures (`official_ops`), respond to injected faults and recover from failures. The 3D panel shows how moving parts interact.
- **CLI Control & Replay** let agents inspect structured responses and users follow each step in the 3D panel.

## Quick Start

On macOS or Linux, run these commands from the repository root with Python 3.11 or later. No API key or model download is required.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
labdojo --version
labdojo check
labdojo workcell > run.json
labdojo panel
```

The example saves simulated readings to `run.json`. Open the [3D panel](http://127.0.0.1:8765/) in English or Chinese to explore the instruments and nine replays. Two examples run locally and seven recordings from the website are included for offline playback. In Replay, import a local JSON or JSONL trajectory to inspect the commands, receipts and transport steps in your browser. Press `Ctrl+C` to stop the panel.

`labdojo check` verifies the local installation and examples. It does not measure agreement with real instruments. The official benchmark and hidden evaluation tasks are outside this preview.

### Run a local LabWorld session

Start a fresh lab and run each command separately. The session keeps the same clock, devices and plate positions until you stop it. If a host has already assigned you a lab, use that connection and skip `start` and `stop`.

```sh
labdojo start
labdojo list --action read_absorbance
labdojo lab path --carrier P1 --to clariostar_2
labdojo transfer P1 --to clariostar_2
labdojo stop
```

The default layout uses 97 of the 98 catalog models across 182 instances, including 90 station arms. `P1` identifies a plate. `clariostar_2` is the second reader of that model. The route preview leaves the plate in place. On arrival the arm moves it from the docked carrier to `clariostar_2.tray`.

For parallel work, use `labdojo start --session demo`, `labdojo --session demo list` and `labdojo stop --session demo`. Only stop sessions you created. See the [agent skill](skills/labdojo/SKILL.md) and [reader walkthrough](skills/labdojo/references/reader.md).

For a local, non-blind session, run `labdojo start --session viewer --panel-port 8767` and open the printed link. Use `labdojo --session viewer` for the agent's commands. **Live pipetting** follows nine workstations and shows each well's simulated volume, component amounts, and mean concentrations. The viewer exposes sample contents to local processes. Stop it with `labdojo stop --session viewer`.

### Evaluate an agent

To create a LabWorld task, edit `task.toml` and the two prompts. Reuse the same directory for local replay, Harbor export, training rollouts and demonstration data. See the [task guide](labdojo/evalkit/README.md#world-task) for supported goals and commands.

```sh
labdojo eval init screen-task --goal screen --lang en
labdojo eval check screen-task --seed 11 --lang en
```

What if a transfer times out after the plate has already arrived? [Create a recovery task](labdojo/evalkit/README.md#handoff-recovery) with `labdojo eval init delivery --goal recovery --fault mixed`. The agent must locate the plate before deciding whether to retry. Reuse the same task in EvalKit, Train or Harbor.

Use **LabDojo Eval** to create an editable task, run a reference policy and verify the result by replaying the run from its initial state. The standalone runner works without Docker or a model account.

```sh
labdojo eval init scale --example balance
labdojo eval run scale --out scale-run --seed 11
labdojo eval verify scale-run
```

Try `colorimeter` for an optical reading, `queue` for a scheduling decision or `reader` for the timing comparison below. You can edit these four templates. The registered `labworld-transfer` example runs an empty plate through LabWorld and checks its final position. Its files are pinned for replay. The [author guide](labdojo/evalkit/README.md) ([Chinese edition](labdojo/evalkit/README.zh.md)) covers agent commands, shared budgets, Harbor export and reporting. These examples use Evaluation Protocol v0.1.

### Validate a scheduler

**LabDojo Validate** compares how two schedulers respond to the same events in a virtual workcell. Start with two runs of the same version. Open `comparison/summary.html` to inspect the results and replay the baseline offline.

```sh
labdojo validate compare --baseline scheduler_a --candidate scheduler_a --transport python --out comparison --html comparison/summary.html
labdojo validate replay --record comparison/baseline
```

Try `scheduler_b` as the candidate with a fresh output directory and report path. This deliberately faulty example produces 8 regressions across 15 scenarios and exits with code 1. The examples use synthetic data and run without hardware.

### Train a route policy

**LabDojo Train** includes a synthetic route selection task called `dispatch`. The agent checks wait, service and delay times on two routes, then sends an empty carrier along the faster one. Collecting and verifying trajectories on macOS or Linux requires only the Python standard library.

```sh
labdojo train collect --task dispatch --seeds 0 1 2 3 --policy random --group-size 4 --workers 2 --out train-run
labdojo train verify train-run
```

This runs a random policy four times in each of four scenarios. `verified` counts trajectories that replay consistently. `passed` counts correct route choices. Change `random` to `reference` and choose a new output directory to collect demonstrations.

Run `labdojo train collect --task labworld-transfer --seeds 11 --group-size 2 --out transfer-batch` to sample the same exercise. Keep the returned manifest digest. The [Eval guide](labdojo/evalkit/README.md#use-labworld-for-evaluation-and-training) shows how to export verified demonstrations from development batches with `labdojo data from-batch`.

To build a supervised fine-tuning dataset, generate fresh demonstrations from four scripted policies. LabDojo replays each trajectory and filters out failed, redundant and duplicate examples. The default split reserves eight high-delay scenarios for evaluation.

```sh
labdojo data generate --out runs/demos
labdojo data verify runs/demos
```

Use a fresh Python 3.12 environment for each trainer. Install `.[train-trl]` for [TRL SFT](examples/trl/sft.py) and [GRPO](examples/trl/grpo.py), or `.[train]` for [verl SFT](examples/verl/sft.sh) and [GRPO](examples/verl/grpo.sh). Run `labdojo data prepare-sft runs/demos --out runs/sft-data` to export Parquet. Keep the original archive for the trainers' `--source` check.

In the verl environment, replace `/models/chat` with a trusted local chat model that supports JSON responses. These commands prepare the training and validation splits and load the GRPO configuration. The `--cfg job --resolve` flags print the resolved configuration without starting training.

```sh
labdojo data prepare-rl runs/demos --out runs/rl --gpus 2
python -m verl.trainer.main_ppo \
  --config-dir "$PWD/runs/rl/config" --config-name labdojo_grpo \
  actor_rollout_ref.model.path=/models/chat \
  algorithm.adv_estimator=grpo actor_rollout_ref.rollout.n=4 --cfg job --resolve
```

You can also try four CPU updates on a small numerical policy. Start in a new terminal at the repository root.

```sh
python3.12 -m venv .venv-train
source .venv-train/bin/activate
python -m pip install '.[train]'
labdojo train fit --device cpu --steps 4 --out train-fit
```

`fit` collects fresh trajectories at each step. Use `labdojo train --help` for policy commands and `labdojo data --help` for dataset commands.

### Calibrate a reader timer

How long does a read take? Fit one fixed duration from three synthetic batches, then measure the error on three later batches. The demo also runs the bundled workcell before and after loading the profile.

```sh
labdojo calibrate demo --out reader-demo
```

The reader job takes **5.0 s** in the original layout and **5.5 s** with the fitted profile. Mean absolute error on the held-out **batch totals** drops from 1.010 s to about 0.023 s. These are synthetic timings. Agreement with physical instruments still requires independent measurements.

Use the same workcell in **LabDojo Eval**. Two reads take 10 s with the default settings and 11 s with the profile. Eval freezes the configuration in the run record so verification works without the original file.

```sh
labdojo eval init reader-task --example reader
labdojo eval run reader-task --seed 11 --out baseline
labdojo eval run reader-task --seed 11 --profile reader-demo/profile.json --out calibrated
labdojo eval verify calibrated
```

See [Use a calibration profile](labdojo/evalkit/README.md#use-a-calibration-profile) to compare both runs under the same time budget and inspect the profile saved with the calibrated run.

<details>
<summary>Use your own timing logs and load a profile in Sim</summary>

The demo writes four JSON files to a new directory. Keep your own logs and fitted profiles local. Each command below runs offline.

```sh
labdojo calibrate fit reader-demo/train.json --out my-reader.json
labdojo calibrate verify my-reader.json reader-demo/train.json reader-demo/holdout.json
labdojo calibrate run my-reader.json > calibrated-run.json
```

- **Logs** use `labdojo.reader-times.v1`. Start with the generated `train.json` and `holdout.json`. Set `source` to `local` in both for your data. Each `records` row has a distinct `group_id`, a date in `YYYY-MM-DD`, an integer `count` from 1 to 96 and a positive `elapsed_s`. Count completed fixed-duration read jobs. Exclude queueing, setup and transfers. The holdout must use later dates and separate groups. The example rejects duplicate count and time pairs within or across logs, including identical rounded values.
- **Profiles** use `labdojo.reader-profile.v1`. The [parser](labdojo/calibration/reader_profile.py) requires the same scope as the logs. It checks the layout, reader ID, asset, fixed mode, seconds and original duration before applying `seconds_per_read` to a new workcell. The supported range is 0.000001 to 86400 seconds. Supply `--layout FILE --workflow FILE` to `run` for a matching local workcell. Option-based or timed reads are outside this example. Regular `labdojo workcell` runs keep their defaults.
- **Comparison** uses [least squares through the origin](labdojo/calibration/reader_timing.py). `verify` reproduces the training fit and reports RMSE, MAE, signed bias (predicted minus observed) and maximum absolute error in seconds. Each held-out batch has equal weight. A successful command means the comparison ran. Check the errors before deciding whether to use the profile.

</details>

<details>
<summary>Running custom workflows</summary>

- `labdojo workcell --workflow FILE --fail-on-halt` exits with status 1 if the simulation halts. The default exits with status 0 for a completed run or a simulated halt. Both modes print the full JSON result. Invalid input exits with status 2.
- `labdojo panel --scenario FILE` expects a [reader demo](labdojo/examples/absorbance_reader.toml). Use `labdojo serve --scenario FILE` for a [session](labdojo/examples/preview.toml). Relative layout paths are checked in the package first, then beside the session file.
- For the optional PyLabRobot executor, run `python -m pip install '.[plr]'` from the repository root.

</details>

<details>
<summary>Python API and instrument contributions</summary>

Use the [Python API](labdojo/sdk.py) to send session commands in process. For example, `lab.command("batch", "commands.txt")` reads a trusted local UTF-8 file. Use `lab.command("batch", "--text", commands)` for command text.

To contribute an instrument, see the [station interface](labdojo/cli/stations/common.py) and [plate hotel adapter](labdojo/cli/stations/plate_hotel.py). Include a public specification, an expected response, and a test for an invalid state.

Run `python -m labdojo check cli_guard cli_core_split preview` from the source tree. Maintainers update the runtime fingerprint after review.

</details>

## Explore LabDojo

[![Sample explorer showing DNA integrity and eight categories of sample components](assets/screenshots/samples.png)](https://labdojo.ziran.science/?lang=en#samples)

[Explore sample dynamics](https://labdojo.ziran.science/?lang=en#samples) to see how two samples can contain the same amount of DNA yet differ in integrity.

| [Automation lines and workcells](https://labdojo.ziran.science/?lang=en#architecture) | [Two-plate scheduling](https://labdojo.ziran.science/replays.html?lang=en#replay=tab=schedule_two_plates&view=occupancy&step=16) |
| --- | --- |
| [![Gallery of 3D workcells and automation lines](assets/screenshots/workcells.png)](https://labdojo.ziran.science/?lang=en#architecture) | [![Step 16 of the two-plate replay with the instrument occupancy timeline](assets/screenshots/scheduling.png)](https://labdojo.ziran.science/replays.html?lang=en#replay=tab=schedule_two_plates&view=occupancy&step=16) |

[![Foundry One replay at step 136 with the four-zone hall, plate readings and the recorded command trace](assets/screenshots/foundry-one.png)](https://labdojo.ziran.science/replays.html?lang=en#replay=tab=foundry_optics&step=136)

**Foundry One** groups six work islands into four functional zones. The color inspection replay uses islands B1 and D1. [Open step 136 of 179](https://labdojo.ziran.science/replays.html?lang=en#replay=tab=foundry_optics&step=136) to see the readings for plate P6 alongside the agent’s decision. Select **Hall Panorama** to see the entire workcell.

### Project links

- [Project website](https://labdojo.ziran.science/)
- [Interactive 3D replays](https://labdojo.ziran.science/replays.html)
  - Closed-loop serial dilution
  - Two-plate multi-device scheduling
  - Multi-device fault detection and recovery
  - Wide-range absorbance and fluorescence quantification
  - Foundry One colour QC on work islands B1 and D1
- Developer documentation in [English](https://labdojo.ziran.science/docs/) and [Chinese](https://labdojo.ziran.science/docs/zh/)

## Release Roadmap

- [x] Public website, 98-asset instrument catalog, interactive 3D replays, and bilingual developer wiki
- [ ] **Technical Report** (Coming Soon)
- [x] [LabDojo v0.1.0 Research Preview](#quick-start) with simulator source, CLI, Python API, and 3D panel
- [x] [LabDojo v0.2.0](#evaluate-an-agent) with Eval and reader timing calibration
- [x] [LabDojo v0.3.0](#train-a-route-policy) with verified demonstrations and native TRL and verl examples
- [x] [LabDojo v0.4.0](#validate-a-scheduler) with scheduler validation, persistent LabWorld sessions, and local trajectory import

## License

Copyright © 2026 LabDojo.

- **Software** including the simulator, CLI, Python API and panel code is licensed under [PolyForm Noncommercial 1.0.0](https://polyformproject.org/licenses/noncommercial/1.0.0).
- **Original documentation and 3D assets** are licensed under [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/).
- **Branding and promotional media** are reserved. No trademark rights are granted. Third-party materials retain their own terms.

Commercial use beyond these permissions requires a separate written license from LabDojo. See [LICENSE](LICENSE) and the third-party notices below.

<details>
<summary>Third-party notices for the panel and film</summary>

[Chinese landscape cover](assets/film/cover-zh.png) · [Chinese portrait cover](assets/film/poster-zh.png) · [English cover](assets/film/cover-en.png)

**Inside One Command** · LabDojo Project. Original music by LabDojo, *The Returning Signal*. LabDojo created the workcell layouts, custom geometry, animation, lighting, sound design and visualizations. The covers use generated artwork based on the film and the Foundry One layout.

- [ChemLab-Assets](https://huggingface.co/datasets/MBZUAI/ChemLab-Assets/tree/3b67020dcccb22e60be3235f32b39d03da5959ab) by Zirui Song, Jiadong Zhang, Jiahao Zhang, Xiaosong Ma, Xiaojun Chang and Xiuying Chen, Mohamed bin Zayed University of Artificial Intelligence. [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/). Adaptations include staging, poses, finishes and selected mechanical components.
- [SimReady-101](https://huggingface.co/datasets/antoniocao/bio-lab-simready-101) by antoniocao. [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). LabDojo compressed the panel models, adjusted the Biomek model’s orientation and joint hierarchy, and relit instrument surfaces for the film.
- [RoboDojo ARX X5](https://huggingface.co/datasets/RoboDojo-Benchmark/RoboDojo/tree/b4fc846/Assets/Robots/x5) under [Apache 2.0](labdojo/panel/models/LICENSE-robodojo). LabDojo converted the USD model to GLB and adjusted the pose and materials.

**PreciseFlex 400**. Adapted from [PyLabRobot resource models](https://github.com/PyLabRobot/pylabrobot/tree/1e77ab11630ecd51b1704ace5008fc487795cf70/pylabrobot/brooks/precise_flex/resource_model).

```text
MIT License

Copyright (c) 2018 dgretton

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

**xArm 6**. Adapted from [UFACTORY xArm ROS2](https://github.com/xArm-Developer/xarm_ros2/tree/ac736c92b02de7ca7e0be6f737d77d46707464d8).

```text
Copyright (c) 2018, UFACTORY Inc.

All rights reserved.

Redistribution and use in source and binary forms, with or without modification,
are permitted provided that the following conditions are met:

    * Redistributions of source code must retain the above copyright notice,
      this list of conditions and the following disclaimer.
    * Redistributions in binary form must reproduce the above copyright notice,
      this list of conditions and the following disclaimer in the documentation
      and/or other materials provided with the distribution.
    * Neither the name of the copyright holder nor the names of its contributors
      may be used to endorse or promote products derived from this software
      without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR
CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL,
EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO,
PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR
PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF
LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING
NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

</details>

## Acknowledgments

We thank the [ChemLab-Assets](https://huggingface.co/datasets/MBZUAI/ChemLab-Assets) team for sharing the 3D instrument models and reference data we used to build LabDojo’s virtual workcells.

We also thank the contributors to [SimReady-101](https://huggingface.co/datasets/antoniocao/bio-lab-simready-101) and [PyLabRobot](https://github.com/PyLabRobot/pylabrobot) for the instrument and robotic arm models featured in the 3D panel.
