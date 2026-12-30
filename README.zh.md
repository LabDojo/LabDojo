<p align="right"><a href="README.md"><img src="assets/lang-en.svg" alt="English" width="108" height="30"></a></p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/labdojo-lockup-light.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/labdojo-lockup.png">
    <img alt="LabDojo" src="assets/labdojo-lockup.png" width="360">
  </picture>
</p>

<h3 align="center">面向 AI 智能体训练与评测的工厂级湿实验仿真平台</h3>

<p align="center">
  <a href="https://labdojo.ziran.science/?lang=zh"><img src="https://img.shields.io/badge/Website-labdojo.ziran.science-2658b8?style=flat-square" alt="官网"></a>
  <a href="https://labdojo.ziran.science/replays.html?lang=zh"><img src="https://img.shields.io/badge/3D_Replays-Interactive_Demo-0d7a6d?style=flat-square" alt="交互式回放"></a>
  <a href="https://labdojo.ziran.science/docs/zh/"><img src="https://img.shields.io/badge/Docs-EN_%2F_%E4%B8%AD%E6%96%87-334155?style=flat-square" alt="文档"></a>
  <img src="https://img.shields.io/badge/Technical_Report-Coming_Soon-b45309?style=flat-square" alt="技术报告即将发布">
  <a href="#快速开始"><img src="https://img.shields.io/badge/Code-v0.4.0_Research_Preview-2658b8?style=flat-square" alt="代码 v0.4.0 研究预览版"></a>
</p>

[![LabDojo 仪器墙，展示单台仪器、机器人工作站和自动化产线](assets/screenshots/instrument-wall.png)](https://labdojo.ziran.science/?lang=zh)

https://github.com/user-attachments/assets/f7ccd4ff-28c4-4afc-94f2-8a5edf5fd50b

影片中的 Foundry One 采用固定脚本演示工作站编排，微观画面展示样品状态的变化。[打开交互式回放](https://labdojo.ziran.science/?lang=zh#replay-entries)，逐步查看仿真运行记录。

## 项目动态

- **[Dec. 29, 2026]** · **[LabDojo v0.4.0 Research Preview](https://github.com/LabDojo/LabDojo/releases/tag/v0.4.0)** 新增 [LabDojo Validate](#验证调度器)，可在相同的模拟故障下对比两个版本的调度器。多条 CLI 命令可以共用一个 [LabWorld 会话](#启动本地-labworld-会话)。评测、Harbor 导出、训练采样和示范数据生成也能复用[同一份工单](labdojo/evalkit/README.zh.md#world-task)。
- **[Dec. 25, 2026]** · **LabDojo v0.3.0 Research Preview** 新增 [LabDojo Data](https://labdojo.ziran.science/docs/zh/guides/train/#_2) 和 [LabDojo Train](#训练路线策略)。你可以生成并复验智能体的示范轨迹，再用 [TRL 或 verl](https://labdojo.ziran.science/docs/zh/guides/train/) 对智能体进行监督微调（SFT）和强化学习（RL）。
- **[Dec. 22, 2026]** · 随 v0.2.0 发布 **LabDojo Eval**。你可以为 AI 智能体[设计并运行湿实验评测](#评测智能体)，让各阶段共用一份资源预算，重放记录以复验得分，或将任务导出到 Harbor。
- **[Dec. 22, 2026]** · 发布 **LabDojo Calibrate** 首个预览版。你可以用自己的日志估算单次读板耗时，也可以[用合成数据离线试跑](#校准读板耗时)。
- **[Dec. 15, 2026]** · **LabDojo v0.1.0 Research Preview** 包含仿真器源码、CLI、Python API 和双语 3D 面板。 [快速开始](#快速开始) · [交互式演示](https://labdojo.ziran.science/?lang=zh#replay-entries) · [文档](https://labdojo.ziran.science/docs/zh/)
- **[Dec. 14, 2026]** · 发布 [LabDojo 公开预览版](https://labdojo.ziran.science/?lang=zh)，包含 3D 仪器目录、自动化工作站及中英文开发者文档。

## 概览

**LabDojo** 是一个面向 AI 智能体训练与评测的工厂级湿实验仿真平台。智能体通过命令行（CLI）操作虚拟仪器和机器人转运系统，根据仪器读数和故障报告调整下一步计划。

所有仪器共享同一个 `LabWorld`。样品从一台仪器转到另一台时，LabDojo 持续追踪其状态。即使智能体在等待，样品也会随仿真时间变化。仿真器单独保存样品的内部状态，只向智能体返回它能观测到的信息。

### 数据一览

| 维度 | 公开范围 |
| --- | --- |
| **实验室资产** | **98** 项仪器与转运设备，涵盖分析检测、蛋白质研究、移液、微孔板处理、核酸与细胞检测及机器人自动化 |
| **样品组分** | 对 **326** 种组分建模，可追踪样品组成的变化，并将每份样品追溯到来源孔位 |
| **仪器动作** | **83** 台仪器共注册 **554** 项 `official_ops` CLI 动作，操作流程参考厂商资料 |
| **工作站与产线** | **12** 套 3D 工作站与自动化产线，从独立筛选工作站到采用平面磁悬浮转运的 **Foundry One** 四工区车间 |

## 核心能力

- **共享仿真时钟**让仪器、移液设备、轨道机械臂和磁悬浮动子在同一时间线上操作和转运同一批载具。
- **样品追踪**贯穿移液、振荡、离心、封膜与撕膜、温控、成像和光学测量。系统逐孔记录液体体积、组分浓度和物理状态的变化，并保留分样来源。
- **仪器建模与 3D 工作站**支持校准和互锁检查（`official_ops`）。可以在仿真中注入故障，观察智能体如何恢复运行，并在 3D 面板上查看机械部件的动作。
- **CLI 控制与回放**让智能体获取结构化的操作结果，也让你能在 3D 面板中逐步查看执行过程。

## 快速开始

在 macOS 或 Linux 上安装 Python 3.11 或更高版本，然后在仓库根目录运行以下命令。无需 API 密钥，也无需下载模型。

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
labdojo --version
labdojo check
labdojo workcell > run.json
labdojo panel
```

示例将仿真读数保存到 `run.json`。打开 [3D 面板](http://127.0.0.1:8765/)，可以切换中英文、浏览仪器和查看 9 个回放。其中 2 个示例在本地运行，另外 7 段官网录制的回放也可离线观看。在「回放」里导入本地 JSON 或 JSONL 轨迹，可以在浏览器中查看命令、回执和逐段转运过程。按 `Ctrl+C` 停止面板。

`labdojo check` 检查本地安装和示例，不衡量仿真与真实仪器的一致性。官方基准和隐藏评测任务不包含在此预览版中。

### 启动本地 LabWorld 会话

以下命令可以逐条执行。会话会保留仿真时钟、设备状态和板的位置。如果宿主已经分配了实验室，直接使用现有连接，跳过 `start` 和 `stop`。

```sh
labdojo start
labdojo list --action read_absorbance
labdojo lab path --carrier P1 --to clariostar_2
labdojo transfer P1 --to clariostar_2
labdojo stop
```

默认布局使用资产目录 98 种型号中的 97 种，共有 182 个设备实例，其中包括 90 台工位机械臂。`P1` 是板号，`clariostar_2` 是第二台同型号读板仪。查路时板留在原位。转运时，动子在工位停靠，机械臂将板送入 `clariostar_2.tray`。

并行实验可用 `labdojo start --session demo` 启动独立会话，用 `labdojo --session demo list` 查询，用 `labdojo stop --session demo` 结束。只停止自己创建的会话。详见 [Agent Skill](skills/labdojo/SKILL.md) 和[读板示例](skills/labdojo/references/reader.md)。

本机非盲测时，用 `labdojo start --session viewer --panel-port 8767` 启动会话并打开终端给出的链接。Agent 用 `labdojo --session viewer` 作为命令前缀。「移液实况」可跟随九款工作站的操作，逐孔显示仿真体积、各组分含量和平均浓度。启用后本机进程也能读取样品内容。用 `labdojo stop --session viewer` 关闭会话和面板。

### 评测智能体

在 LabWorld 中自建工单，只需编辑 `task.toml` 和中英文题面。用同一份工单进行本地复验、导出 Harbor 任务、采集训练轨迹和生成示范数据。可用目标和完整命令见[工单指南](labdojo/evalkit/README.zh.md#world-task)。

```sh
labdojo eval init screen-task --goal screen --lang zh
labdojo eval check screen-task --seed 11 --lang zh
```

转运超时了，板可能已经送到。用 `labdojo eval init delivery --goal recovery --fault mixed` [创建交接恢复工单](labdojo/evalkit/README.zh.md#handoff-recovery)，让智能体查清板位再决定是否重试。EvalKit、Train 和 Harbor 可以共用这份工单。

使用 **LabDojo Eval** 创建可编辑的任务，运行参考策略，并从初始状态回放运行过程以复验结果。独立运行器无需 Docker 或模型账户。

```sh
labdojo eval init scale --example balance
labdojo eval run scale --out scale-run --seed 11
labdojo eval verify scale-run
```

还可以用 `colorimeter` 读取光学信号，用 `queue` 测试调度决策，或用 `reader` 比较下文的两种读板耗时。这四个模板可以自行修改。另一个示例 `labworld-transfer` 在 LabWorld 中转运一块空板，并核对托盘中的实际板号。为保证复验一致，该示例固定了文件版本。如何接入智能体、共享预算、导出到 Harbor 和汇总结果，详见[自建评测指南](labdojo/evalkit/README.zh.md)（[英文版](labdojo/evalkit/README.md)）。这些示例使用 Evaluation Protocol v0.1。

### 验证调度器

**LabDojo Validate** 让两个调度器在相同的虚拟工位上处理一组事件。先用同一版本跑两次，打开 `comparison/summary.html` 查看差异，再离线复验基线记录。

```sh
labdojo validate compare --baseline scheduler_a --candidate scheduler_a --transport python --out comparison --html comparison/summary.html
labdojo validate replay --record comparison/baseline
```

把 `--candidate` 改为 `scheduler_b`，并换一个新的输出目录和报告路径。这个故意带错的示例应在 15 个场景中产生 8 项回归，命令以状态码 1 退出。示例只使用合成数据，不连接真实仪器。

### 训练路线策略

**LabDojo Train** 提供了一个合成空载调度任务 `dispatch`。智能体先查看两条路线的等待、处理和延迟时间，再为空载具选择总耗时较短的路线。在 macOS 或 Linux 上，采样和复验只需 Python 标准库。

```sh
labdojo train collect --task dispatch --seeds 0 1 2 3 --policy random --group-size 4 --workers 2 --out train-run
labdojo train verify train-run
```

这组命令让随机策略在 4 个场景中各尝试 4 次。`verified` 表示能复现的轨迹数，`passed` 表示选对路线的次数。把 `random` 换成 `reference` 并指定新的输出目录，就能采集参考策略的示范。

用 `labdojo train collect --task labworld-transfer --seeds 11 --group-size 2 --out transfer-batch` 采集同一空板任务的轨迹。独立保存命令返回的批次摘要，再按[自建评测指南](labdojo/evalkit/README.zh.md)用 `labdojo data from-batch` 从开发批次中导出复验通过的示范。

要为监督微调（SFT）准备数据，可以让四种脚本策略分别生成示范。LabDojo 逐条重放，剔除失败、有多余操作或重复的轨迹。默认另留 8 个高延迟场景做验证。

```sh
labdojo data generate --out runs/demos
labdojo data verify runs/demos
```

为每个训练框架单独建立 Python 3.12 环境。安装 `.[train-trl]` 可运行 [TRL SFT](examples/trl/sft.py) 和 [GRPO](examples/trl/grpo.py)，安装 `.[train]` 可运行 [verl SFT](examples/verl/sft.sh) 和 [GRPO](examples/verl/grpo.sh)。用 `labdojo data prepare-sft runs/demos --out runs/sft-data` 导出 Parquet，保留原始档案供训练时通过 `--source` 复验。

在 verl 环境里，将 `/models/chat` 换成可信的本地 JSON 对话模型目录。以下命令生成训练和验证数据，再让 verl 解析 GRPO 配置。保留 `--cfg job --resolve` 时只打印配置，不启动训练。

```sh
labdojo data prepare-rl runs/demos --out runs/rl --gpus 2
python -m verl.trainer.main_ppo \
  --config-dir "$PWD/runs/rl/config" --config-name labdojo_grpo \
  actor_rollout_ref.model.path=/models/chat \
  algorithm.adv_estimator=grpo actor_rollout_ref.rollout.n=4 --cfg job --resolve
```

如果想先用 CPU 体验训练，可以在新终端进入仓库根目录，运行下面的命令，对一个小型数值策略做 4 次更新。

```sh
python3.12 -m venv .venv-train
source .venv-train/bin/activate
python -m pip install '.[train]'
labdojo train fit --device cpu --steps 4 --out train-fit
```

`fit` 每轮重新采样。用 `labdojo train --help` 查看策略命令，用 `labdojo data --help` 查看数据命令。

### 校准读板耗时

一次读板需要多久？下面的示例用前三批合成数据拟合单次读板耗时，再用后三批数据检验误差。它还会在加载配置前后分别运行一次内置工作站。

```sh
labdojo calibrate demo --out reader-demo
```

默认配置下，单次读板耗时 **5.0 秒**。加载校准配置后，单次耗时为 **5.5 秒**。在留出的三批数据中，按**每批总耗时**计算的平均绝对误差从 1.010 秒降至约 0.023 秒。示例使用合成数据，验证真机精度仍需独立实测。

在 **LabDojo Eval** 中，对同一工作站和随机种子分别运行两次评测。每次评测都读板两次，默认配置共用 10 秒，校准后共用 11 秒。Eval 将校准配置及其摘要保存在运行记录中，复验时无需原始文件。详见[使用校准配置](labdojo/evalkit/README.zh.md#使用校准配置)。

```sh
labdojo eval init reader-task --example reader
labdojo eval run reader-task --seed 11 --out baseline
labdojo eval run reader-task --seed 11 --profile reader-demo/profile.json --out calibrated
labdojo eval verify calibrated
```

<details>
<summary>使用自己的计时日志并在 Sim 中加载配置</summary>

演示会向新目录写入四个 JSON 文件。请将自己的日志和拟合配置保存在本地。以下命令均离线运行。

```sh
labdojo calibrate fit reader-demo/train.json --out my-reader.json
labdojo calibrate verify my-reader.json reader-demo/train.json reader-demo/holdout.json
labdojo calibrate run my-reader.json > calibrated-run.json
```

- **日志**使用 `labdojo.reader-times.v1`。可从生成的 `train.json` 和 `holdout.json` 开始，使用自己的数据时将两者的 `source` 设为 `local`。每条 `records` 记录需要不同的 `group_id`、`YYYY-MM-DD` 格式日期、1 至 96 的整数 `count` 和正数 `elapsed_s`。计数应为已完成的固定时长读板作业，不包括排队、准备和转运。留出集须使用更晚的日期和独立分组。示例会拒绝日志内或跨日志重复的计数与时间组合，包括舍入后相同的值。
- **配置**使用 `labdojo.reader-profile.v1`。[解析器](labdojo/calibration/reader_profile.py)要求其作用范围与日志一致，在将 `seconds_per_read` 应用于新工作站前检查布局、读板仪 ID、资产、固定模式、秒数和原始时长。支持的范围为 0.000001 至 86400 秒。向 `run` 提供 `--layout FILE --workflow FILE` 可指定匹配的本地工作站。带选项或定时读板不在此示例范围内。普通 `labdojo workcell` 运行仍使用默认值。
- **比较**使用[过原点的最小二乘法](labdojo/calibration/reader_timing.py)。`verify` 复现训练拟合，并以秒为单位报告 RMSE、MAE、有符号偏差（预测值减观测值）及最大绝对误差。每个留出批次权重相同。命令成功仅表示比较已运行，请检查误差后再决定是否使用该配置。

</details>

<details>
<summary>运行自定义工作流</summary>

- `labdojo workcell --workflow FILE --fail-on-halt` 在仿真中止时以状态码 1 退出。默认模式在运行完成或仿真中止时均以状态码 0 退出。两种模式都会输出完整 JSON 结果。输入无效时以状态码 2 退出。
- `labdojo panel --scenario FILE` 接受[读板仪演示](labdojo/examples/absorbance_reader.toml)。对于[会话](labdojo/examples/preview.toml)，使用 `labdojo serve --scenario FILE`。相对布局路径先在包内查找，再在会话文件所在目录查找。
- 使用可选的 PyLabRobot 执行器时，在仓库根目录运行 `python -m pip install '.[plr]'`。

</details>

<details>
<summary>使用 Python API 和贡献新仪器</summary>

使用 [Python API](labdojo/sdk.py) 在进程内发送会话命令。例如，`lab.command("batch", "commands.txt")` 读取可信的本地 UTF-8 文件。使用 `lab.command("batch", "--text", commands)` 可直接提供命令文本。

贡献仪器时，请参考[工作站接口](labdojo/cli/stations/common.py)和[板库适配器](labdojo/cli/stations/plate_hotel.py)。请提供公开规格、预期响应和无效状态测试。

在源码树中运行 `python -m labdojo check cli_guard cli_core_split preview`。维护者会在审查后更新运行时指纹。

</details>

## 探索 LabDojo

[![样品浏览器展示 DNA 完整性和八类样品组分](assets/screenshots/samples.png)](https://labdojo.ziran.science/?lang=zh#samples)

[探索样品动态](https://labdojo.ziran.science/?lang=zh#samples)，看看为什么两份样品中的 DNA 质量相同，完整性却可能不同。

| [自动化产线和工作站](https://labdojo.ziran.science/?lang=zh#architecture) | [双板调度](https://labdojo.ziran.science/replays.html?lang=zh#replay=tab=schedule_two_plates&view=occupancy&step=16) |
| --- | --- |
| [![3D 工作站和自动化产线图集](assets/screenshots/workcells.png)](https://labdojo.ziran.science/?lang=zh#architecture) | [![双板回放第 16 步及仪器占用时间线](assets/screenshots/scheduling.png)](https://labdojo.ziran.science/replays.html?lang=zh#replay=tab=schedule_two_plates&view=occupancy&step=16) |

[![Foundry One 回放第 136 步，展示四区域大厅、板读数和录制的命令轨迹](assets/screenshots/foundry-one.png)](https://labdojo.ziran.science/replays.html?lang=zh#replay=tab=foundry_optics&step=136)

**Foundry One** 的六个工作岛分属四个功能区。色板质检回放涉及 B1 和 D1 两个工作岛。[跳到第 136 步（共 179 步）](https://labdojo.ziran.science/replays.html?lang=zh#replay=tab=foundry_optics&step=136)，可以同时查看 P6 板的读数和智能体的决策。选择「大厅全景」可查看整个工作站。

### 项目链接

- [项目官网](https://labdojo.ziran.science/?lang=zh)
- [交互式 3D 回放](https://labdojo.ziran.science/replays.html?lang=zh)
  - 闭环梯度稀释纠偏
  - 双板多机并发调度
  - 多机故障检测与恢复
  - 宽量程吸光度与荧光定量
  - Foundry One B1 和 D1 工作岛色板质检
- 开发者文档有[中文版](https://labdojo.ziran.science/docs/zh/)和[英文版](https://labdojo.ziran.science/docs/)

## 发布路线图

- [x] 上线项目官网、包含 98 项资产的仪器目录、交互式 3D 回放和双语开发者 Wiki
- [ ] **技术报告**（即将发布）
- [x] [LabDojo v0.1.0 Research Preview](#快速开始)，包含仿真器源码、CLI、Python API 和 3D 面板
- [x] [LabDojo v0.2.0](#评测智能体)，支持自建评测和读板计时校准
- [x] [LabDojo v0.3.0](#训练路线策略)，支持示范数据复验和 TRL、verl 原生训练示例
- [x] [LabDojo v0.4.0](#验证调度器)，新增调度器验证、跨进程共享 LabWorld 会话和本地轨迹导入

## 许可证

Copyright © 2026 LabDojo.

- **软件**包括仿真器、CLI、Python API 和面板代码，采用 [PolyForm Noncommercial 1.0.0](https://polyformproject.org/licenses/noncommercial/1.0.0) 许可。
- **原创文档和 3D 资产**采用 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/) 许可。
- **品牌和宣传媒体**保留所有权利，不授予商标权。第三方材料适用各自的条款。

超出上述许可范围的商业用途需要 LabDojo 另行提供书面许可。详见 [LICENSE](LICENSE) 及以下第三方声明。

<details>
<summary>面板和影片的第三方声明</summary>

[中文横版封面](assets/film/cover-zh.png) · [中文竖版封面](assets/film/poster-zh.png) · [英文封面](assets/film/cover-en.png)

**Inside One Command** · LabDojo Project。原创音乐由 LabDojo 创作，曲名为 *The Returning Signal*。LabDojo 创作了工作站布局、自定义几何、动画、灯光、声音设计和可视化内容。封面使用基于影片和 Foundry One 布局生成的图像。

- [ChemLab-Assets](https://huggingface.co/datasets/MBZUAI/ChemLab-Assets/tree/3b67020dcccb22e60be3235f32b39d03da5959ab)，作者为 Mohamed bin Zayed University of Artificial Intelligence 的 Zirui Song、Jiadong Zhang、Jiahao Zhang、Xiaosong Ma、Xiaojun Chang 和 Xiuying Chen。[CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)。改编包括场景布置、姿态、表面效果和部分机械部件。
- [SimReady-101](https://huggingface.co/datasets/antoniocao/bio-lab-simready-101)，作者 antoniocao。[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。LabDojo 压缩了面板模型，调整了 Biomek 模型的方向和关节层级，并为影片重新设置了仪器表面灯光。
- [RoboDojo ARX X5](https://huggingface.co/datasets/RoboDojo-Benchmark/RoboDojo/tree/b4fc846/Assets/Robots/x5)，采用 [Apache 2.0](labdojo/panel/models/LICENSE-robodojo) 许可。LabDojo 将 USD 模型转换为 GLB，并调整了姿态和材质。

**PreciseFlex 400**。改编自 [PyLabRobot resource models](https://github.com/PyLabRobot/pylabrobot/tree/1e77ab11630ecd51b1704ace5008fc487795cf70/pylabrobot/brooks/precise_flex/resource_model)。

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

**xArm 6**。改编自 [UFACTORY xArm ROS2](https://github.com/xArm-Developer/xarm_ros2/tree/ac736c92b02de7ca7e0be6f737d77d46707464d8)。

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

## 致谢

感谢 [ChemLab-Assets](https://huggingface.co/datasets/MBZUAI/ChemLab-Assets) 团队分享构建 LabDojo 虚拟工作站所使用的 3D 仪器模型和参考数据。

同时感谢 [SimReady-101](https://huggingface.co/datasets/antoniocao/bio-lab-simready-101) 和 [PyLabRobot](https://github.com/PyLabRobot/pylabrobot) 的贡献者提供 3D 面板中展示的仪器和机械臂模型。
