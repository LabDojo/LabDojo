# 用 LabDojo 自建评测

[English](README.md) · Evaluation Protocol v0.1

在本地写题、接入自己的 Agent，用原始记录重新评分。五道教学题随安装包提供。它们只演示评测流程，不能作为官方榜单或真机验证结果。

## 1. 任务与预算

使用 Python 3.11 或更高版本。在包含 `pyproject.toml` 的 Research Preview 源码目录运行 `python -m pip install .`。独立运行只需要 Python。以下命令在空目录中执行，每次指定新的输出目录。

<a id="world-task"></a>
### 自建 LabWorld 工单

`eval init` 默认创建一份声明式工单。`task.toml` 指定目标、初态、转运模式和预算。`instruction.md` 与 `instruction.zh.md` 写给智能体。可选目标有 `peak`（找出读数最高的孔）、`screen`（按阈值筛选）、`swatches`（虚拟色样操作）和 `recovery`（处理转运故障）。这些目标使用 LabWorld 内置的状态和评分逻辑。新工单无需提供 Python 执行器。修改工单后请更新任务版本，保留原文件以便复验。

```sh
labdojo eval init screen-task --goal screen --lang zh
labdojo eval check screen-task --seed 11 --lang zh
```

`check` 会跑参考策略、复验轨迹，并检查缺少操作证据的提交是否被拒绝。下面用同一目录采集两个开发用样本。每条轨迹使用独立状态。请保管采集回执，按其中的摘要复验批次。`screen-messages/samples.jsonl` 只收录通过复验和评分的对话。参考轨迹用于检查流程，不计作模型盲测成绩。

```sh
labdojo eval run screen-task --out screen-run --seed 11 --lang zh
labdojo eval verify screen-run --task screen-task
labdojo train collect --world-task screen-task --seeds 11 --group-size 2 --lang zh --out screen-batch > screen-collection.json
PIN=$(python -c 'import json, sys; print(json.load(sys.stdin)["manifest_sha256"])' < screen-collection.json)
labdojo train verify screen-batch --expected "$PIN"
labdojo data from-batch screen-batch --expected "$PIN" --out screen-messages
```

完整工单默认每次采样进程最多运行 300 秒，其他任务默认 30 秒。`--timeout-s` 可单独设置这个上限。调整它不会增加工单的仿真时间或操作额度。

若已安装 Docker 和 Harbor，可在隔离环境中重跑参考策略。最后一行需要传入单个试次目录。每次使用新的任务输出路径和作业名。

```sh
labdojo eval export-harbor screen-task --out screen-harbor --seed 11 --lang zh --agent oracle
harbor run -p ./screen-harbor -a oracle -e docker --jobs-dir ./jobs --job-name screen-test
labdojo eval verify-harbor ./jobs/screen-test/screen-harbor__*/ --task screen-task --agent oracle
```

`instruction.zh.md` 可选。只有英文题面时，EvalKit 和 Train 使用同一份原文，保留对应的工单摘要。修改任何题面后须重新采集。

<a id="handoff-recovery"></a>
#### 转运中断后如何恢复

按顺序把空板 `P1` 送到 `clariostar_2.tray` 和 `bench.out`。请求丢失和回执丢失可能产生相同的提示。收到异常后，先用 `labdojo list --kind plates` 核对板位。如果板已到达就继续，没到才重试。未经确认就重试，即使最终送到也无法通过。

```sh
labdojo eval init delivery --goal recovery --fault mixed --lang zh
labdojo eval check delivery --seed 0 --lang zh
labdojo train collect --world-task delivery --policy reference --seeds 0 1 --group-size 2 --workers 2 --lang zh --out delivery-batch
labdojo eval export-harbor delivery --out delivery-oracle --seed 0 --lang zh --agent oracle
```

`mixed` 按种子从八类故障中选取一类。另建工单时，可用 `--fault none` 做无故障对照，也可指定 `request_lost` 或 `receipt_lost`。完整选项见 `eval init --help`。转运故障适用于 `full-v2` 布局的 `auto` 或 `direct` 模式，也可用于 `peak` 和 `screen`。工单文件和参考解留在宿主端。盲测请使用下方的终端导出方式。

#### 接入自己的 Harbor 终端

导出时指定 `--agent terminal --model MODEL`，生成的任务不含参考解。模型名用来标识记录，不会自动调用模型。智能体使用宿主分配的终端，通过 `labdojo help` 查看命令，不执行 `start`、`stop`，也不传 `--request-id`。导出目录、凭据与裁判记录由宿主保管。

此版本提供容器内 CLI 和记录核验，模型驱动由宿主提供。核验外部驱动时，在 `verify-harbor` 或 `metrics` 上指定 `--agent terminal --model MODEL --terminal-adapter MODULE:CLASS NAME VERSION`。三项标识取自运行前审定的配置，分别对应 Harbor 的 `agent.name` 或 `agent.import_path`（二选一）、`agent_info.name` 和 `agent_info.version`。核验器不导入该模块。省略适配器参数时仅接受原有驱动标识。

宿主写入 `agent/answer.txt` 和按顺序记录每次命令的 `agent/terminal.jsonl`。每行包含从 1 开始的 `seq`、唯一 `id`、`command`、`exit_code`、`stdout`、`stderr`。在 `agent_result.metadata` 提供 `model`、`completed`、`commands`、`thread_sha`、`instruction_sha`、`transcript_sha`、`answer_sha` 和 `completed_ids_sha`。摘要使用 SHA-256，题面先去除首尾空白，终端记录与答案保留换行，命令编号列表使用 EvalKit 的规范 JSON。核验示例见[合成记录测试](../tests/validate_evalkit_world.py)。这些检查只能确认记录吻合，模型来源仍由可信宿主保证。

### 使用 Python 任务模板

```sh
labdojo eval list
labdojo eval init scale --example balance
labdojo eval check scale --lang zh
labdojo eval run scale --out run-11 --lang zh --seed 11
labdojo eval verify run-11
```

参考策略称量一次，读到 100 mg，报告偏差为 0 mg。复验结果应为 `strict_pass=true`、`score=1`，消耗一次动作、一次读数和两秒仿真时间。用 `--example` 更换模板。

| 模板 | 任务 | 通过条件 |
| --- | --- | --- |
| `balance` | 用合成天平诊断固定偏差 | 至少称量一次，偏差正确 |
| `colorimeter` | 用 LabDojo 仿真读板仪预测惰性色液浓度 | 三个孔均有有效读数，绝对误差不超过 0.008 mM |
| `reader` | 在 Calibrate 示例工作站上重复读板 | 完成两次读板，报告扣除空白后的平均吸光度，绝对误差不超过 0.0001 OD |
| `queue` | 在合成串行产线上调度两个空载具 | 先检查，按需校准，按时完工，报告与实际记录一致 |
| `labworld-transfer` | 在 LabWorld 中搬运空板 | 将 `P1` 送入 `clariostar_2.tray`，提交与实际位置相符的结果 |

上述 Python 模板最多读取四个输入文件。`task.toml` 定义 `[task]`、`[budget]` 和可选的公开 `[parameters]`。`instruction.md` 是英文题面，可选的 `instruction.zh.md` 提供中文题面。`task.py` 在宿主机上实现任务和评分规则。其他文件不进入任务快照。提交物类型可选 `state`、`claim`、`diagnosis`、`prediction` 或 `method`。题目作者负责定义答案格式、证据要求和判分办法，包括方法题的独立验收。

所有阶段共用一个状态和一份预算。`actions` 是已受理的动作数，`time_s` 是仿真秒数，`wall_s` 是从启动起经过的实际秒数，包含暂停时间。这三项必填且为正整数。在 `[budget]` 中添加 `reads`、`tips` 等非负整数即可计量其他资源。启动时可多次指定 `--limit 名称=整数`。每次操作的所有费用一起结算。预算不够时不改状态、不扣部分费用、不返回这次观测，仍可执行更便宜的操作。达到实际时限后只能按超时封存。

### 用同一座 LabWorld 仿真室评测和训练

下面的命令分别创建一次评测和两次训练回合。每个回合都从独立的空板场景开始，使用相同的原生转运和计费接口。示例先用 `path` 查路，再用 `transfer` 搬板。只有空板实际进入托盘且提交位置正确才能得分。

```sh
labdojo eval init transfer-task --example labworld-transfer
labdojo eval run transfer-task --out transfer-run --seed 11 --lang zh
labdojo eval verify transfer-run
labdojo train collect --task labworld-transfer --seeds 11 --group-size 2 --lang zh --out transfer-batch > transfer-collection.json
PIN=$(python -c 'import json, sys; print(json.load(sys.stdin)["manifest_sha256"])' < transfer-collection.json)
labdojo train verify transfer-batch --expected "$PIN"
labdojo data from-batch transfer-batch --expected "$PIN" --out transfer-messages
```

预期评测的 `strict_pass` 为 `true`，训练复验的 `verified` 和 `passed` 均为 2。一次转运可能消耗多次动作和搬运额度。宿主根据原生回执计费。此题的四个文件须与安装时登记的摘要一致，`--trust-task` 也不能覆盖这项检查。需要自定义任务时可从 `balance` 等模板开始。

将采集时的 `transfer-collection.json` 单独保存在可信位置。导出时用其中的 `manifest_sha256` 锁定批次。直接从收到的归档中读取摘要无法证明来源。请保留宿主记录，供每次导出时复验。

`from-batch` 要求完整的 `dev` 批次。它逐轮重放并比对公开样本，只把严格通过的回合写入 `transfer-messages/samples.jsonl`，本例预期 `selected=2`。每行 `messages` 从公开题面开始，交替记录决策和下一次决策前已收到的回执，不含宿主评分或种子。也可以用 `--task dispatch --seeds 0 11 --policy fixed` 采集。只要批次含有留作验证的高延迟工况（任一路径延迟至少 26 秒），就无法导出该批次。

### 使用校准配置

用同一道题和同一块模拟染料板比较两种计时设置。Calibrate 用合成数据拟合单次读板耗时，并用留出数据比较误差。Eval 在启动时把配置交给 Sim，由 Sim 核对工作站、设备、读板模式和原始耗时，只对本次运行生效。

```sh
labdojo calibrate demo --out reader-demo
labdojo calibrate verify reader-demo/profile.json reader-demo/train.json reader-demo/holdout.json
labdojo eval init reader-task --example reader
labdojo eval check reader-task --profile reader-demo/profile.json
labdojo eval run reader-task --seed 11 --out baseline
labdojo eval run reader-task --seed 11 --profile reader-demo/profile.json --out calibrated
labdojo eval verify calibrated
```

两次读板分别合计 10 秒和 11 秒。两次运行都加上 `--limit time_s=10`，改用新的输出目录。默认配置刚好完成，校准组的第二次读板超出预算，已用时间仍为 5.5 秒。制板和上板已经在计时前完成。原来的 `colorimeter` 使用另一台读板仪，仍为每次 8 秒。

`check`、`open`、`run` 和 `export-harbor` 接受 `--profile FILE`。当前支持 `labdojo.reader-profile.v1` 固定耗时吸光度读板配置。任务必须显式支持该配置。文件格式和设备适配检查无法证明真机精度。使用自己的数据时，请先审阅 `calibrate verify` 输出的留出误差。

宿主在 `record.json` 的 `identity.profile` 保存完整配置。报告包含 `profile_schema`、`profile_source` 和规范化 JSON 的 `profile_sha256`。恢复和复验使用封存副本，无需原文件。请保留原运行版本和独立保存的记录摘要。Agent 只能看到正常回执和预算消耗。Harbor 将配置保留在独立的仿真服务中。

### 改成自己的题

先运行 `labdojo eval init my-scale --example balance` 复制一份模板。比如想要求两次测量一致，可以在复制出的 `task.py` 中把天平的 `grade` 换成下面的函数，并把 `reference` 里的 `if not view["events"]:` 换成 `if len(view["events"]) < 2:`。同时修改中英文题面、任务编号和版本号，写明证据要求。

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

执行前先检查作者代码。`--trust-task DIR` 会在当前用户权限下执行指定目录中的 Python。只对亲自审过的本地原件使用，切勿指向陌生人提供的归档。复验自定义题时需要同一份文件。请保存修改前后的版本。`check` 检查配置和初态，评分正确性需用正反例验证。

| 作者函数 | 约定 |
| --- | --- |
| `start(seed, parameters)` | 返回初态。随机性从给定种子产生。私有量放在状态中。 |
| `start_with_profile(seed, parameters, profile)` | 可选。宿主传入已解析的 `ReaderProfile`。用 `load_workcell(workcell_factory=profile.build)` 校验并构造工作站。需要重建时，将 `profile.as_dict()` 放入私有状态。参见[读板示例](examples/reader/task.py)。 |
| `step(state, action)` | 返回新状态、公开观测对象、费用对象。状态是副本。无效动作抛 `ValueError`。每次受理自动扣一次动作。`time_s` 可用有限非负小数秒，按十进制值精确累计后核对预算。其他额外费用为非负整数。 |
| `grade(state, events, answer)` | 仅在交卷后运行。返回布尔 `passed`、0 到 1 的 `score`、对象 `details`。检查已受理事件中的证据。 |
| `reference(view)` | 可选。读取公开视图，返回下一条决策，供默认运行和 Harbor 参考解使用。 |

所有输入输出均使用有限的 JSON 值，对象键必须是字符串。请保持函数可重复执行，不读系统时间、不依赖全局随机数、不做外部写入。复验会重新调用这些函数。归档只保存题目文件，不打包作者环境。Harbor 镜像提供 Python 3.13 标准库和公开版 LabDojo 运行时。

## 2. 操作与提交

```sh
labdojo eval open scale --out manual --seed 11 --lang zh --limit reads=1
labdojo eval task --run manual
labdojo eval act '{"command":"weigh"}' --run manual --id first
labdojo eval stage report --run manual --id next
labdojo eval resume --run manual
labdojo eval budget --run manual
labdojo eval submit '{"offset_mg":0}' --run manual --id final
labdojo eval verify manual
```

相同 `--id` 和相同内容返回原回执，换内容要换编号。`stage` 只标记阶段。`resume` 恢复公开视图。交卷后禁止改答。`act` 和 `submit` 支持 JSON、`@文件` 或从标准输入读取的 `-`。

固定脚本每行写一条决策。运行 `labdojo eval run scale --actions plan.jsonl --seed 11 --out scripted`。

```jsonl
{"action":{"command":"weigh"}}
{"submit":{"offset_mg":0}}
```

要根据读数决定下一步，可以把下面的内容保存为 `agent.py`。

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

每轮启动一次受信任的命令，标准输入包含题面、公开参数、已受理事件、预算、阶段和上一条回执 `previous`。标准输出只能是一条 `action`、`stage` 或 `submit` 决策。宿主先检查额度。适配器进程成功启动后，宿主会在发送输入前扣一次 `model_calls`。程序无法启动时不扣额度，启动后报错或超时仍计一次。在 macOS 和 Linux 上，超时会终止适配器所在的进程组。请让子进程留在该组内，每次启动只请求模型一次。模型标签由运行者提供。以上例子使用脚本，不调用付费模型。本地命令有本机文件权限，请勿把不受信任的 Agent 放在宿主机上运行。

## 3. 验收与 Harbor

`verify` 从冻结的任务和种子重放，核对回执、耗时记录、末态摘要、预算与得分。可用 `--expected` 传入事先在受信位置保存的运行摘要。记录内的摘要本身不能证明来源。请保留原版安装包。宿主目录中的 `record.json` 包含题目代码和种子，只供评测方使用。

要隔离 Agent，请安装 Harbor 和 Docker。以下命令在 Harbor 0.26.0 上验证。首次构建需要能获取基础镜像。

```sh
labdojo eval export-harbor scale --out scale-harbor --seed 11 --lang zh
harbor run -p ./scale-harbor -a oracle -e docker --jobs-dir ./jobs --job-name scale-test
labdojo eval verify ./jobs/scale-test/*/verifier
```

导出目录含验收凭证、评分代码和可选的参考答案。目录内的 `.gitignore` 会让 Git 默认忽略全部内容。请将目录留在宿主机上，不要强制提交或发给 Agent。`main` 容器中的普通用户通过 `labdojo eval task`、`act`、`budget`、`stage`、`resume` 和 `submit` 访问独立服务，不需要 `--run`。验证脚本请求复验后保存 `record.json` 和 `reward.json`。有 `reference` 才生成 `oracle`，它回放本次种子的参考操作。换用真实 Agent 时，导出时传入 `--model` 记录实际模型版本。Harbor 自行发起的模型调用无法由本地命令计量，导出时不接受 `model_calls`。

用下面的可选测试自动对比本地和 Docker 的记录。测试核对 Agent 是否完成、观测、答案、末态、消耗和评分，实际耗时可不同。

```sh
python -m labdojo.tests.validate_evalkit --harbor harbor --out paired --example queue
```

## 4. 结果汇总

```sh
labdojo eval run scale --out run-18 --lang zh --seed 18
labdojo eval metrics run-11 run-18
```

只有校准配置摘要（或都用默认配置）、任务快照、运行版本、语言、预算设置、运行方式和模型标签一致的记录才可合并。每个种子计一次。`pass_rate` 为严格通过率，`mean_score` 为平均分。答错、超时或未交计入分母。未封存、版本不符、复验失败或适配器异常时先排查原因。宿主确认 Agent 已结束且未提交时，可用 `verify --finish` 封存。命令退出码零表示执行成功，通过与否看 `strict_pass`。
