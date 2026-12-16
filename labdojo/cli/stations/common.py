"""阶段 2 设备适配器的公共接口。后续子任务只读本文件就能写适配器。

一台设备写一个模块 cli/stations/<模块名>.py，导出模块级常量 STATION（一个 Station）。
__init__.py 在包导入时扫描本目录并自动登记，不需要改 __init__.py。第一批的模块名是
plate_sealer、plate_peeler、centrifuge、plate_incubator、absorbance_reader_tray。
别的角色接入新资产（例如多通道移液头）先读下面"如何接入新资产"一节。
共用文件 devices.py、session.py、core.py、dryrun.py、visibility.py 按下面的字段分发，
适配器不改它们。接口只增不改：新字段必须带默认值，已有字段的含义和调用签名不变。

本模块只依赖内核的公开错误类和 cli.move_checks，不读任何隐藏状态。

Station 的字段
--------------
asset           资产类型，如 "plate_sealer"。注册表按它分发，不同资产的同名动作互不冲突。
actions         {动作名: StationAction}。
access          门盖标志名："lid"、"door"、"hood"、"tray" 之一，没有门盖为 None。
                设备公开状态里对应 f"{access}_open"，也可由 public_state 钩子提供。
                场景 [public.handling] access = "explicit" 时，搬板前检查两端的公开标志。
                内核模拟的门盖在搬完后用公开方法 f"open_{access}" 恢复成打开状态。
access_duration_s
                可选，开关门盖、托盘和装卸配重的耗时（秒，非负有限数），默认 None。
                优先级：布局设备实例的 access_duration_s > Station.access_duration_s > 全局
                STATION_PARAMETERS["access.action_duration_s"]（0 s），会话加载时校验。
                当 StationAction.duration is access_duration 时，真实执行和 dry-run 均按
                session.access_duration_s(device) 取值。
explicit_only   True 表示这套登记只在显式场景生效。试点资产（读板仪）用它，
                pilot_dev 不带开关时这台设备完全走试点路径。
layout_opt_in   True 表示只在布局实例 [devices.<设备 ID>] 指明 cli_enabled = true 时启用。
                同一资产仍可保留默认查询登记。省略 cli_enabled 或填 false 使用默认登记。
settings        可设参数白名单。None 表示目录里的全部设置，() 表示不开放任何设置。
manual          可选，manual(catalog) 返回本资产的说明书字典（purpose、principle），
                None 时取 catalog[asset]["manual"]。catalog 是 instrument_assets.toml 的 instruments 表。
unseal_fix      可选的英文提示模板，含 {device}。布局里有带这个字段的设备时，
                封着的板移液被拒绝的 fix 改用它（撕膜机用）。
reader_kernel   可选，读板仪内核别名（如 "absorbance_reader"）。非 None 时复用对应试点读板仪的
                动作别名（_starts）、读板故障表、focal_height 默认值，并允许外部作业与该 Workcell
                读板仪共用同一设备。
wavelength_enum 可选，波长整数元组或列表。声明后，继承的 read_absorbance 动作直接以它作为
                wavelength 入参的枚举值。wavelength_enum 不随布局参数变化。

StationAction 的字段
--------------------
name            动作名，call DEVICE NAME。
description     英文一句话，describe 显示。
synchronous     True 为同步动作，在锁内执行并直接返回 result。False 为作业，返回 job-N。
                作业经 Workcell.device_job 启动，必须登记在该接口支持的内核设备上。
                板必须落位在该设备端口，设备故障时一律报 DeviceFaulted。会话加载时校验登记。
category        计费类别，固定 "actions"。measurement=True 的动作另计 1 次 reads。
measurement     作业结果是否为测量值（批内延迟释放，另计 reads）。
charges_reads   默认 True。measurement 为 True 而本字段为 False 时，结果仍按测量释放，但不计 reads，
                budget 也不必列 reads（调度 2026-11-27：Selekt 的 UV 曲线随运行交出，不另外计费）。
cancel          设备对象上停止方法的名字，如 "stop_incubation"。None 表示不可取消。
                取消和会话封口都调用 getattr(设备对象, cancel)(now_s=内核时间)，
                返回值是内核作业记录。
kernel_action   作业动作：内核步骤名和设备能力名，与目录 capabilities 一致，如 "seal_plate"。
                同步动作：Workcell.device_command 的命令名，None 时取 name。
arguments       arguments(device, parameters, plate) 返回入参规格字典，写法同
                device_commands.arg(...)，可以带 range_from。parameters 是目录参数并上
                实例参数。plate 是公开板视图，会话加载时校验界限传 None。
                动态界限（离心力）在这里用 parameters 算出数值。None 表示没有入参。
validate        可选，validate(view, values)，只抛 ValidationError。用于依赖板或设置的
                公开参数检查。不扣费，不计批。
needs_plate     只对同步动作生效。True 时先检查板已在本设备端口落位。作业必须填 True（默认）。
allow_faulted   只对同步动作生效。True 时设备故障也允许执行（开关门盖）。作业必须填 False（默认）。
require         require(view, values, checks)，设备互锁。只读公开视图，抛
                DefinedExecutionError（用本模块的 reject）。真实执行和 dry-run 调用同一个
                函数。view 的键：device（设备 ID）、asset、state（设备公开状态字典，含
                state、plate_id、plate_seal、门盖标志等）、settings（当前设置）、plate
                （公开板视图：id、format、port、sealed、well_volume_ul、well_capacity_ul）、
                inventory（名义库存）、routes、devices、parameters、ports。后四项见下文。
                dry-run 里 plate["sealed"] 可能是 None（未知），state["state"] 可能是
                "runtime_check"。遇到未知量不要下结论，往 checks 追加一句英文核对提示
                （例如 SEAL_CHECK）后放行。真实执行时 checks 是一个丢弃的列表。
                检查顺序由框架固定：参数校验，预算准入，板位，占用，故障，require。
start           作业动作必填。start(device_obj, values, settings) 调用设备对象的公开
                启动方法并返回内核作业号，例如 device_obj.seal(温度, 时间)。只能用公开方法。
                内核在启动时就让作业失败（离心机 imbalance）不需要特殊处理：框架登记
                作业后立刻结算，call 直接以该故障失败，作业状态为 failed。
apply           同步动作可选。apply(session, device, values) 自己完成状态变化。
                None 时框架调用 Workcell.device_command(kernel_action 或 name)，
                只适用于 plate_devices 里的设备。读板仪托盘要给 apply。
                返回字典时它就是 result，返回 None 时 result 取 returns_state。
duration        duration(values) 返回秒数或 None。作业动作：指令时长，None 表示时长由内核
                决定（封膜的压合加装卸）。同步动作：由框架推进的时长，None 表示 0。
nominal_duration
                可选。nominal_duration(values) 根据公开入参返回供真实执行准入检查的秒数。
                仅有 apply 的同步动作可声明，与 duration 互斥。会话加载时校验这两项约束。
                真实执行在互锁和预留量检查通过后，按内核当前时点加名义耗时并取最邻近
                整微秒核对时间预算。时间不足时不扣尝试费，apply 不执行。通过后由 apply
                使用 session.synchronous_clock() 记录内核实际推进的时间。
                dry-run 投影名义状态后把时间标为未知，并提示核对实际交付和耗时。
                此路径不调用钩子，时间下限保持原值。
timing          可选。timing(view, values) 用公开视图和参数返回名义秒数、StationTiming 或 None。仅有 apply 的
                同步动作可声明，与 duration、nominal_duration 互斥。会话加载时校验。
                StationTiming(nominal_s, upper_bound_s) 声明执行前已知的上界。真实执行和 dry-run
                在扣尝试费前按上界准入。只返回秒数时按名义时长预检。None 表示没有提前估计。
                dry-run 按名义时长投影，上界与名义值不同时将后续时钟标为待核对。
                apply 按实际耗时记账，每段执行前用
                session.synchronous_clock(duration_s=实际秒数) 核对预算。
time_budget_first
                可选，默认 False。新转运动作可在 timing 中根据公开路线提前核对预算。
                True 时先检查尝试费和时长，再检查设备互锁和预留量。timing 必须能在门盖关闭时计算。
project         可选，project(view, values, checks)，dry-run 在动作通过检查后调用，
                对 view 原地写名义效果（例如把 state["lid_open"] 置 True）。
                同时声明了 settle 的作业动作，推演开始前已经受理的作业也由它补写名义效果，
                见下文"已受理作业的 dry-run 结算"。
project_end     可选，project_end(view, checks)，dry-run 在作业可能已经结束时调用
                （经过任何耗时步骤之后）。结果取决于隐藏故障的量在这里置为未知，
                例如 mark_seal_unknown。
result          可选，result(record, elapsed_s) 返回作业公开结果的白名单投影。record 是
                内核作业记录的副本，终态时有 record["result"]。elapsed_s 是账本上的
                实际时长，作业未结束时为 None。时长类字段用 elapsed_s，不抄内核浮点。
                返回的每个字段都要在 visibility_contract/17_cli.toml 的 cli_result
                （可取消的还有 cli_cancel）里登记过。
progress_result 可选，外部作业记录中的列表字段。列表有完整条目时允许在作业运行中调用 result。
                列表长度增加后，会话把 job.released_seq 置回 None，允许再次发布累计结果。
                因此对声明了本字段的作业，view["jobs"][handle]["released"] 与内部待发布判断里的
                released 均表示"最新一份累计结果是否已交出"，而非"是否曾经发布过"。
                同一长度的累计结果只分配一次 release_seq，重复 result 或终态无新增条目时不重发。
accept          可选，accept(record) 返回只出现在 call 受理回执里的附加字段
                （离心的 speed_rpm），要在 cli_call 里登记过。
returns_state   同步动作执行后返回的设备公开状态字段名，如 ("lid_open",)。
partial         部分效果字段名（result 返回的某个时长字段，如 "incubated_s"）。作业失败且
                时间已推进时，这个字段写进错误回执的 side_effects，要在 cli_error 里登记过。
preconditions   describe 显示的英文前置条件。
returns         describe 显示的返回字段：{字段名: {"description": ..., "unit": ...}}。
                作业动作的 job、status、started_s 等通用字段由框架补上。

costs           可选，costs(values) 返回准入时扣的计数字典，如 {"actions": 1, "tips": 8}。
                None 时为 {"actions": 1}，measurement=True 的作业另加 {"reads": 1}。
                拒绝时同样按它扣尝试费。键必须是会话的计数器名。
                声明了 charges 的动作不再使用 costs。
budget          describe 的 budget 里除 actions 以外要列出的计数器名，如 ("tips", "inventory")。
charges         可选，charges(values, pricing) 返回 (attempt, reserve) 两个计数字典，把尝试费和
                生效量分开。pricing 是场景定价的副本（session.pricing，含 transfer_actions 的
                "command" 或 "dispense"）。声明后优先于 costs，框架不再调用 costs。口径同试点
                的单通道 transfer：
                  1. 准入：先核对 attempt 的额度，不够时报 BudgetExhausted，不扣费。
                  2. 板位、占用、故障、require 任何一项拒绝：只扣 attempt。
                  3. 互锁全部通过后核对 attempt 加 reserve 的额度（同名计数器相加），不够时报
                     BudgetExhausted，不扣费，apply 不执行。
                  4. 同步动作：核对名义耗时后扣 attempt，再调用 apply。生效量由 apply 在会话
                     锁内用 session.charge 自己扣（按内核实际完成的量，放在 finally 里），
                     框架不扣 reserve。
                     作业动作：没有 apply，受理时框架把 attempt 和 reserve 一起扣。
                dry-run 的顺序与真实执行相同。它看不到实际生效量，通过互锁后按 reserve 扣
                名义生效量，所以 reserve 应等于一切顺利时 apply 会扣的量。
                没有声明 charges 的动作保持原有口径（costs 或默认的 actions 1）。
preflight_project
                可选，preflight_project(view, values)，整批语法预检的名义效果钩子。批次
                （真实执行和 dry-run）在扣批额和执行任何一条之前，按顺序对每条命令做公开参数
                检查。登记动作先调 validate，通过后调本钩子，对 view 原地写这条命令的名义效果
                （孔体积、库存、设备公开状态里的计数），同一批里后面命令的 validate 就能看到。
                view 是预检自己的副本，不影响会话和 dry-run 之后的逐步推演。只写名义量，
                不抛错，不扣费。单条命令不经过它。dry-run 逐步推演阶段的名义效果仍由 project
                负责，两者通常共用同一个函数。预检阶段的拒绝是 ValidationError，整批不扣费。
settle          可选（H1），只用于作业动作。settle(session, device, job) 在作业进入 completed、failed 或
                cancelled 时由 Session.finish 在会话锁内调用一次，时间已记到作业终点。会话封口冻结的
                aborted 作业不调用，内核生成器抛内部异常时也不调用。job 是公开作业记录：job、device、
                action、status、values（受理时的规范化入参）、settings（受理时的设置副本）和 result。
                非测量作业的 result 是 public_result 投影（含本动作 result 钩子给出的字段）。
                measurement=True 的作业只给 public_job 作业视图，不给读数，名义账本不能依赖尚未释放的测量。
                只按这些公开量经 session.nominal_wells_at(device) 改名义孔账本，或改 session.station_object(device)，
                不改内核真实状态，不扣费，不推进时间，不抛错。dry-run 不调用它，名义效果由 project 负责
                （推演内启动的作业在受理时写，推演前已受理的作业按下文"已受理作业的 dry-run 结算"写）。
                同步动作声明它时会话加载报错。
allow_running   可选（H8），默认 False，只用于同步动作。True 时跳过"本设备有作业在运行"的 DeviceBusy 检查，
                真实执行和 dry-run 一致（qPCR 的 analyze 在运行中也可用）。不放宽 needs_plate 和
                allow_faulted 的检查。作业动作声明它时会话加载报错。
external        可选（H9），默认 False，只用于作业动作。True 表示作业跑在适配器自己的调用层上（批次设备），
                不经 Workcell.device_job。此时 start 的签名改为 start(obj, device, values, settings)，obj 是
                session.station_object(device)，返回调用层的作业号（字符串）；needs_plate 必须为 False，
                duration 必须为 None（时长取自调用层），设备不能是 Workcell 的内核设备，Station 必须声明
                job_record、job_end 和 advance，cancel 不为 None 时还必须声明 stop。cancel 只作可取消标记
                （任意非空字符串，例如 "cancel"），取消和封口改调 Station.stop。会话加载时校验这些约束。
                检查顺序：预算准入，本设备作业占用，故障（view["state"]["state"]），require，然后调用 start。
                声明了 charges 时，require 通过后先核对尝试费加预留量，再调用 start（调用层会改状态）。
                调用层在 start 里抛出的 DefinedExecutionError 按互锁拒绝计尝试费。dry-run 不调用 start，
                作业没有计划到期点，附运行时核对提示（EXTERNAL_DURATION_CHECK）。

Station 的其他钩子
------------------
prepare         可选，prepare(device, instance, faults)，会话建内核之前调用。instance 是布局里
                这台设备的字典（可原地改），faults 是场景 hidden.faults 里给这台设备的配置。
                None 时框架把非空的 faults 写进 instance["faults"]，由内核校验故障名。
setup           可选，setup(session, device)，内核工作站建好之后调用一次，用来做设备自己的
                会话级初始化（例如往 session.settings[device] 写初值）。返回值不是 None 时
                由会话保存为这台设备的适配器对象，用 session.station_object(device) 取回
                （没有则为 None）。apply 里用它保存枪头盒、通道状态这类内核没有的设备状态。
                它和 session.device_object(device)（内核设备对象）互不影响。
public_state    可选，public_state(obj) 返回并入设备公开状态的字典，obj 是 station_object
                （setup 没有返回值时为 None）。每次生成公开设备视图时调用：read DEVICE、
                read DEVICE FIELD（钩子给出的字段名可以点名读取）、公开快照（失败回执的
                state_after、dry-run 的 state_after）和适配器互锁看到的 view["state"]。
                list 只列设备的资产类型，不含状态。字典并在内核公开字段之后，同名键覆盖。
                资产没有内核设备对象（也不是试点的 liquid_handler）时，基础状态只有
                {"state": "idle"}，其余全部由本钩子给出。返回的内容全部对 agent 可见，只放
                操作员看得到的量，字段名先在 visibility_contract/17_cli.toml 的
                cli_device_view（public_state.<字段>）登记。不要与 device、asset、time_s、
                settings、active_job、jobs、hardware 重名。必须是纯函数，不改 obj。
evaluator_state 可选，evaluator_state(obj) 返回这台设备的评估方记录（可 JSON 序列化的字典）。
                并入 session.evaluator_state()["stations"][设备 ID]，随每条回执写进评估方
                jsonl 的 hidden_state，不进任何 agent 可见输出（回执、log、describe、read、
                list、dry-run）。每条回执调用一次，要轻。单次动作的评估方回执（例如各通道
                真实体积）由 apply 存进 obj，再由本钩子带出。没有设备声明本钩子时
                evaluator_state() 不含 "stations" 键。
recoverable     设备是否有可恢复的故障状态。False 时 recover 按"不支持"拒绝。默认 True。
faults          可选，{故障 ID: {"description": 英文说明, "fix": 英文提示}}。
                用 raise station.fault(故障 ID) 报告。故障状态由适配器维护。
recover         可选，recover(session, device)，为没有内核对象的设备复位。实际状态、搬板和
                时间由回调结算。推进内核时用 session.synchronous_clock() 记账。
recover_timing  可选，recover_timing(view) 从公开状态返回名义秒数、StationTiming 或 None，
                语义同 timing。真实执行在互锁通过后、扣恢复尝试费前检查时限。
recover_project 可选，recover_project(view, checks) 原地写回 dry-run 下的其他名义效果。
                缺省只投影设备进入 idle。
catalog_entry   可选，catalog_entry() 返回本资产的目录条目（结构同 instrument_assets.toml 的
                [instruments.<资产名>]）。会话加载目录后，资产不在 instrument_assets.toml 里时
                用它补进会话目录，内核工作站也用补全后的目录建设备。已在 instrument_assets.toml
                里的资产不被覆盖。用于登记在别的目录文件里的资产（例如 pipetting_assets.toml）。
                有实例显式启用时，用可执行登记提供的物理目录，缺省回退到查询目录。
                动作和状态仍按各实例的登记选择。
                插件里的目录（例如 task_plugins/assay_controls.py 的 CATALOG）在本函数体内惰性导入，
                不在 cli/ 模块顶层导入 task_plugins（导入这个包会加载并校验全部插件）。
configure       可选（H3）。configure(device, layout, workflow, config) 在 prepare 之后、建内核工作站
                （Workcell 或 workcell_factory 的工厂）之前调用一次。layout 是整个布局字典，workflow 是交给
                内核的工作流字典，都可以原地改，但只允许改 workflow 的 plate、initial_wells、stocks、
                environment、extra_plates（CONFIGURABLE_WORKFLOW）和本设备的实例 layout["devices"][device]，
                改了别处会话加载报错。带成分的初始孔（sample_state 对象，场景 TOML 写不出）在这里写进
                workflow["initial_wells"]。config 是 session.station_config(device) 的值。
                返回 None 或一个可 JSON 序列化的字典。字典是评估方记录，并入
                session.evaluator_state()["stations"][设备 ID]["configured"]，不进任何 agent 可见输出。
                configured 是保留键，覆盖 evaluator_state 钩子的同名键。调用时内核还没建好，只能用 config。
workcell_factory
                可选（H4）。workcell_factory() 返回一个公开工厂 factory(catalog, layout, workflow) -> Workcell，
                插件模块在本函数体内惰性导入。工厂必须是 WORKCELL_FACTORIES 白名单里某个公开名字指向的
                对象（按身份比对），第一版只有 task_plugins/sample_handling.py 的 WORKCELL。一个布局至多
                一台设备声明。不在白名单里、多台声明或工厂没有返回 Workcell 时，会话加载报 ValueError，
                消息写明设备、资产和原因，不退回基类工作站。工厂在构造时已经把开局板装进开局端口的设备时，
                会话跳过开局装板。白名单里的工厂类不覆盖 Workcell.move_plate、device_job、settle，
                测试 validate_cli_station_hooks_b2 钉住这一点。
settings_specs  可选（H6）。settings_specs(specs, parameters, specifications) 在 devices.settings_spec 解析目录
                设置之后调用，返回同样设置名的规格字典。parameters 是设备实时参数的副本，specifications 是
                目录 specifications 表的副本，specs 是可以原地改的副本。只能收紧 minimum、maximum、
                exclusive_minimum、exclusive_maximum，缩小 enum，或者补白名单（devices.ALLOWED_ADDED_SPEC_FIELDS）
                内的字段：显示字段 temperature、max_rate、hold_seconds、repeats、min_rate、melt_min_increment_c
                （public_spec 会把它们放进 describe），以及唯一允许的语义字段 allow_melt（使热程序接受 melt 键，
                与旧仪器层 device_commands.py 的行为保持一致，内核也支持熔解曲线）。改名、删字段、新增白名单
                之外的字段、改其他已有字段或放宽界限时报 ValueError，会话加载时先核对一遍。set 的校验、describe
                和 dry-run 都用收紧后的规格。
view_jobs       可选（H8），默认 False。True 时本设备的适配器视图多一个 view["jobs"]：
                {作业句柄: {"device", "action", "status", "released"}}，覆盖本会话的全部作业。
                released 表示测量已交给 agent（单条 result 或批次结束时的释放），非测量作业恒为 False，
                所以批内完成的测量在批次结束前都是 False。dry-run 里 status 是推演值（可能是 runtime_check），
                推演中新开的作业 released 为 False。没有声明时视图的键保持原样。

阶段 3 钩子（H9 到 H13）
----------------------
这些钩子服务没有 Workcell 内核对象、自带时钟和作业账本的调用层（批次设备）。obj 一律是
session.station_object(device)（setup 的返回值），device 是布局里的设备 ID。几台设备共用一个调用层时，
setup 可以各自返回一个持有同一调用层的句柄（cli/stations/batch_common.py 的 BatchHandle）。
job_record     （H9）job_record(obj, device, kernel_id) 返回调用层作业记录的副本，至少含 status（running、
                completed、failed、cancelled 或 stopped）、started_s、expected_finish_s（调用层自己的秒数），
                终态时含 finished_s，失败时 error 是故障 ID。只读，不推进调用层。框架在受理、结算、取消和重算时调用，
                记录交给 result、accept 钩子和 public_job（error 在 DEVICE_ERRORS 或 Station.faults 里时公开为
                error_id）。
job_end        （H9）job_end(obj, device, kernel_id) 返回作业真实结束的调用层秒数（中途故障返回故障时点）。
                只给宿主用：在调用层的深拷贝上推进到结束点再读记录，只用公开方法，不能改真实调用层的随机数、
                样品、作业和设备状态。框架用它定账本到期点，不进任何 agent 输出。调用时机：外部作业受理后一次；
                本调用层上的同步动作（装卸）、set 转发、取消、恢复、新作业受理之后，对全部运行中的外部作业各重算一次。
                重算得到的到期点不早于当前账本时点，早于当前时点时框架报内部错误。
stop           （H9）stop(obj, device, kernel_id) 在当前时点停止作业并返回作业记录。取消（cancel JOB）和会话封口
                时调用，调用层此时已在账本时点。只在动作声明了 cancel 时调用。
advance        （H10）advance(obj, native_s) 把调用层推进到 native_s（调用层秒数）。账本每次前进（等待、同步动作、
                作业结算）后由 Session 对每台声明它的设备调用一次，native_s 是账本时点的换算值
                float(Decimal(n) / 10**6)，与 Workcell 用同一个换算；作业结算时先推进到 job_end 给出的结束点。
                框架按对象记录已推进到的时点，只会传更大的值。几台设备共用一个调用层而各有句柄时，后面几次调用
                应当是空操作（先比较调用层时钟），batch_common 的协议已经这样做。必须满足拆分等价：一次推进到
                T 和分几段推进到 T，作业记录和调用层时钟逐字段相同。
settings_source
                （H11）settings_source(session, device) 返回设置规格字典，结构同目录的 [settings] 表（每项至少有
                type 和 effect）。声明后 devices.settings_spec 用它代替目录设置，白名单 settings 和 H6 的
                settings_specs 照常作用其后。必须是纯函数。
apply_settings （H11）apply_settings(session, device, values) 把 set 转给调用层（例如层的 set_parameters），
                调用层的单值和交叉校验在这里执行，拒绝时抛 ValidationError 或 DefinedExecutionError，
                session.settings 不变。通过后框架才把 values 并进 session.settings。只在真实执行时调用，
                dry-run 对声明了它的设备附核对提示（SETTINGS_FORWARD_CHECK）。
labware        （H12）labware(obj) 返回载具公开清单（列表），每项只保留 LABWARE_FIELDS 里的字段：id、format、
                label、device（所在设备 ID，台面上为 None）、position（设备上的位置名，台面上为 None）、
                nominal_volume_ul（名义体积，可省略）。list --kind labware 汇总全部声明设备的清单，内容相同的
                记录只列一次，按 id、device、position 排序。没有任何设备声明时 list 的输出和用法文字不变，
                --kind labware 仍按未知类别拒绝。必须是纯函数，字段先在 17_cli.toml 的 cli_list 登记。
move_require   （H13）move_require(view_state, port, role, checks) 搬板端点互锁，纯函数。view_state 是端点所属设备的
                公开状态（public_state），port 是端点端口 ID，role 是 "source" 或 "target"。拒绝时用 reject 抛
                DefinedExecutionError，按互锁拒绝扣搬板尝试费（actions 1、moves 1），板不动、工作站不停。
                devices._move 在 before_move（显式门盖检查）之后、内核搬板之前按源端、目标端的顺序调用，
                dry-run 在门盖检查之后用推演状态调用同一个函数，状态未知时往 checks 追加英文核对提示后放行。
                自带搬板动作的转运适配器可以在 require 里调用 require_move_endpoints 复用同一检查。

外部作业的时间口径（H9、H10）
----------------------------
账本到期点取 job_end 的结束点换算成的最邻近整微秒，公开的 expected_finish_s 取调用层记录的 expected_finish_s，
两者取较大值。作业到期时框架先把调用层推进到 job_end 的结束点，再读 job_record 作为终态记录，然后把账本
记到到期点。dry-run 不预演外部作业：作业状态为 runtime_check，时长和结束时点都标为运行时检查。

已受理作业的 dry-run 结算
------------------------
声明了 settle 的作业，真实执行在终点才写名义效果，公开快照里看不到。dry-run 开始时，会话里状态为 running、
动作同时声明了 settle 和 project 的作业由 visibility.pending_settlements 交给 dryrun.simulate（参数 pending），
内容只有受理时的规范化入参和设置副本（与 settle 的 job["values"]、job["settings"] 相同，都是 agent 自己给的）。
它们只存在推演对象里，不进 state_after、逐条结果、回执或日志，也不含读数或 [hidden] 配置。

推演每经过一次耗时步骤，框架对其中可能已经结束的作业调用一次 project(view, values, checks)，values 是受理时的
入参，view 与普通 project 相同，只是 view["settings"] 换成受理时的设置副本。判断口径只用公开量：
  1. 推演时间已知时，作业公开的 expected_finish_s 不晚于当前时点才结算（等待时长覆盖到期点、同步动作的
     已知耗时覆盖到期点）。
  2. wait 该作业时，以这次等待最晚能到的时点为界（到期点，给了 --max 时取较早者）。--max 早于到期点时不结算。
  3. 推演时间已经未知（经过搬板、移液、未知时长的等待之后）时，视为可能已经结束，结算。
多个作业同时满足时按到期点、再按受理顺序结算。每个作业至多结算一次，dry-run 里 cancel 过的作业不再结算。
作业的状态和核对提示不变：经过耗时步骤后仍是 runtime_check，附 "Verify progress and possible faults"。
真实执行的 settle 时机不变，dry-run 不调用 settle。适配器不需要为此改动，project 写"一切顺利完成时"的
名义效果即可，与推演内启动的作业共用同一个函数。批次的整批语法预检（preflight_project）不做这一步，
真实执行和 dry-run 的预检口径因此保持一致。

场景隐藏配置（H2）
------------------
场景可以给每台设备一张隐藏表 [hidden.stations.<设备 ID>]，键名和取值由适配器约定。设备 ID 不在布局里、
表不是表、或者表里有保留键 seed 时，会话加载报 ValueError。session.station_config(device) 返回这张表的
副本并附场景种子 {"seed": hidden.seed}，没有这张表的设备只得到 {"seed": ...}。它只给执行钩子用
（configure 的 config 参数、setup、apply、settle 里调用），取到的值不能写进回执、public_state、describe、
result 或 dry-run 输出。整个 [hidden] 已经作为 configuration 进评估方记录。

结构化参数（H5）
----------------
规格的 range_from 可以引用 specifications.<名字>，从目录 [instruments.<资产>.specifications] 取值；
其他引用和原来一样按点号后的名字查实例参数。thermal_protocol 的 temperature_from、rate_from 由
命令入口的同一个解析器解析。thermal_protocol、choices、object、objects 四种类型在命令行给字符串时
按 JSON 解析（同 mix），--args 给的对象原样校验。dry-run 规范化对这四种类型用完整规格（command_specs 的
check_specs），保证和真实执行同样校验。

原生规格（H11）
--------------
type = "native" 的入参或设置：命令行给字符串时按 JSON 解析（"1" 解析成整数 1，普通文字要加引号），--args 给的值
原样保留，框架不做 check_value，只检查必填。动作入参由 StationAction.validate 调调用层的公开校验函数
（例如 analytical_station.check_setting、physchem_devices.check），拒绝时抛 ValidationError，不扣费不计批。
设置由 Station.apply_settings 在真实执行时交给调用层校验。描述和单位写在规格的 description 里。普通字符串、
数和布尔值仍用原有类型，native 只给调用层专有的结构（timetable、segments、pick_list 一类）。

作业结果投影（H7）
------------------
visibility.public_result 先处理试点读板和成像，然后是登记动作的 result 钩子，最后才是试点 shake。
登记动作与试点动作同名（加热摇床的 shake）时走适配器的 result，不落进试点分支。

如何接入新资产
--------------
1. 在 cli/stations/ 下新增一个模块，文件名任意（不以下划线开头），导出模块级常量
   STATION = Station("<资产名>", actions={...}, ...)。资产名是布局里 devices.<id>.asset 的值。
   它应是 instrument_assets.toml 的 instruments 表里已有的键；不在那里的资产（例如登记在
   pipetting_assets.toml 里的多通道移液头）用 catalog_entry 提供目录条目，不改旧清单文件。
2. 包导入时 stations/__init__.py 会扫描本目录，把每个模块的 STATION 交给 stations.register。
   也可以显式调用 stations.register(station)。同资产的默认和布局启用登记各自保留。
   会话内用 session.station(device) 取得该实例实际选中的登记。
3. 登记之后，devices.py 的 actions、argument_specs、validate_public_call、call_device，
   core.py 的 describe 和失败状态，dryrun.py 的检查和推演，session.py 的初始化、取消和
   封口，都先查注册表。登记里的动作与试点动作同名（例如 transfer）时，登记的适配器
   替换试点实现，试点对该动作的参数别名、默认值和计费都不再生效，全部由适配器声明。
   试点资产想保留原有动作、只增加新动作时，actions 里只放新动作即可。
4. 钩子签名一览（都是可选，除非注明）：
       Station.prepare(device, instance, faults) -> None
       Station.setup(session, device) -> None 或适配器对象（session.station_object(device)）
       Station.public_state(obj) -> 并入设备公开状态的字典
       Station.evaluator_state(obj) -> 评估方记录字典（只进评估方日志）
       Station.fault(error_id) -> 待抛出的站点 CLI 故障
       Station.recover(session, device) -> None（无内核设备的真实复位）
       Station.recover_timing(view) -> 秒数、StationTiming 或 None
       Station.recover_project(view, checks) -> None（dry-run 恢复的名义效果）
       Station.catalog_entry() -> 目录条目字典
       Station.manual(catalog) -> {"purpose": str, "principle": str, ...}
       Station.configure(device, layout, workflow, config) -> None 或评估方记录字典（H3，建内核之前）
       Station.workcell_factory() -> factory(catalog, layout, workflow) -> Workcell（H4，白名单）
       Station.settings_specs(specs, parameters, specifications) -> 收紧后的设置规格（H6）
       Station.view_jobs = True -> view["jobs"]（H8）
       Station.job_record(obj, device, kernel_id) -> 调用层作业记录副本（H9）
       Station.job_end(obj, device, kernel_id) -> 真实结束的调用层秒数（H9，深拷贝预演，只给宿主）
       Station.stop(obj, device, kernel_id) -> 停止后的作业记录（H9，取消和封口）
       Station.advance(obj, native_s) -> None（H10，账本前进后推进调用层）
       Station.settings_source(session, device) -> 设置规格字典（H11）
       Station.apply_settings(session, device, values) -> None（H11，set 转给调用层）
       Station.labware(obj) -> 载具公开清单列表（H12）
       Station.move_require(view_state, port, role, checks) -> None（H13，搬板端点互锁）
       Session.station_config(device) -> [hidden.stations.<device>] 的副本加 seed（H2）
       StationAction.settle(session, device, job) -> None（H1，作业终态后调用一次）
       StationAction.allow_running = True -> 运行中也可执行的同步动作（H8）
       StationAction.external = True -> 外部作业，start(obj, device, values, settings) -> 调用层作业号（H9）
       规格 type = "native" -> 命令行字符串按 JSON 解析，不经 check_value，由 validate 调调用层的公开校验（H11）
       StationAction.arguments(device, parameters, plate) -> {参数名: 规格}
       StationAction.validate(view, values) -> None，只抛 ValidationError
       StationAction.costs(values) -> {计数器名: 数量}
       StationAction.charges(values, pricing) -> (attempt, reserve)，声明后不再用 costs
       StationAction.preflight_project(view, values) -> None（整批语法预检的名义效果）
       StationAction.require(view, values, checks) -> None，拒绝时用 reject 或抛出 station.fault 的返回值
       StationAction.start(device_obj, values, settings) -> 内核作业号（作业动作必填）
       StationAction.apply(session, device, values) -> None 或结果字典（同步动作）
       StationAction.duration(values) -> 秒数或 None
       StationAction.nominal_duration(values) -> 秒数（内核推进时间的同步动作）
       StationAction.timing(view, values) -> 秒数、StationTiming 或 None（内核推进时间的同步动作）
       StationAction.project(view, values, checks) -> None（dry-run 名义效果）
       StationAction.project_end(view, checks) -> None（dry-run 作业可能已结束）
       StationAction.result(record, elapsed_s) -> 公开结果字典
       StationAction.accept(record) -> call 受理回执的附加字段
   view 的量均为公开配置或名义状态。inventory 是 {储液名: {"volume_ul": 名义余量}}。
   routes 是由 source、target、mover、duration_s 组成的路线记录列表。
   ports 是端口 ID 到公开元数据的映射，包含已登记的 device、asset_port、accepts、capacity。
   devices 是设备 ID 到公开设备记录的映射，含 public_state、settings、active_job 等。
   view["state"] 和 view["settings"] 与当前设备记录里的 public_state 和 settings 共享对象。
   parameters 是本设备在布局中声明的实例参数，取自 prepare 之前的配置。
   逐步推演和静态前检分别使用自己的名义快照，后续动作能读取前序钩子的投影。
   project 和 preflight_project 可原地改名义板位、库存、设置和设备的 public_state。
   routes、ports、parameters 为只读输入。
5. apply 返回字典时，它就是同步动作的 result（字段要在契约 cli_call 里登记过），
   返回 None 时 result 取 returns_state 列出的公开状态字段。apply 在会话锁内执行。
   apply 推进内核时用 session.synchronous_clock() 记账，做法参照 devices._transfer。
   用 timing 或 nominal_duration 声明这类动作的时间准入，由框架在扣尝试费前统一核对。
   转运和恢复在计算出精确时长或可信上界时返回 StationTiming。实际分段执行前把该段秒数
   传给 session.synchronous_clock(duration_s=...)，通过后再推进内核和改变该段板位。
   部分执行后需要抛错时，可用 session.side_effects({"elapsed_s": 秒数, "port": 板位})
   登记本次错误回执的部分效果。每个字段都可省略，无法确认板位时可传 None。
   回执用失败终点的实际账本耗时和公开板位填写已登记的字段。
   声明了 charges 的动作在 apply 里扣生效量：
       before = 内核账本读数
       try:
           with session.synchronous_clock(): 推进内核
       finally:
           session.charge({"tips": 实际装上的枪头数, "inventory": 实际完成的取液笔数})
   读板仪显式托盘（登记了 close_tray）的场景里，托盘开着读数的提示指向
   "call <device> close_tray"，describe 的读数前置条件也由命令层按显式口径给出。
6. 约束：只用内核和设备对象的公开方法（守护测试禁止 cli/ 下任何非 self 的下划线属性
   访问、打补丁和继承旧清单里的类）。互锁只读 view，不读隐藏状态。agent 可见文字用英文。
   新的 result 字段先在 visibility_contract/17_cli.toml 登记。测试按"测试约定"一节导出序列。
7. 批次设备（自带调用层、没有 Workcell 内核对象）用 cli/stations/batch_common.py 的工厂：
   protocol 选 ANALYTICAL、BIOPHYSICS、PHYSCHEM、COMPOUND 之一，batch_station 生成默认登记，
   with_labware_actions 生成 cli_enabled 实例才有的 load_labware、unload_labware 登记。
   工厂已经填好 setup、advance、job_record、job_end、stop、recover 和外部作业动作，适配器补
   catalog_entry、public_state、evaluator_state、faults、入参规格和校验。批次目录不在
   instrument_assets.toml 里，catalog_entry 用 batch_common.catalog_entry(目录名, 资产) 读出并补上 manual。

宿主孔间转移开关
----------------
宿主 Workcell 可以声明公开属性 allows_well_transfer，表示该布局是否允许孔间或列间转移。
读法一律为 getattr(workcell, "allows_well_transfer", True) is not False：未声明、为 True 或其他
非 False 值均视为允许，仅在明确为 False 时禁止。visibility.station_inputs 写入布尔键 "well_transfer"；
visibility.station_view 仅在该键为 False 时才写入 view["well_transfer"] = False，允许时不出现该键。

搬板钩子
--------
before_move、after_move 由 devices 的搬板路径调用，适配器不需要调用。
require_move_access 是纯函数，真实执行和 dry-run 共用。
新增转运站点在 validate 中用 cli.move_checks.validate_route(view, target) 查路线，
在 require 中用 require_move_ready(view, target, checks, access_flags=...) 查互锁。
显式门盖映射按端点设备 ID 提供。timing 可从 validate_route 返回的路线中读取 duration_s。

测试约定
--------
每个 tests/validate_cli_station_*.py 模块可以导出下列序列，五个共用测试自动汇总
（格式见 tests/cli_station_cases.py）：VISIBILITY_COMMANDS、PARITY_SEQUENCE、
DRYRUN_CASES、WAIT_SPLIT_CASES、MANUAL_ACTIONS。
"""

from dataclasses import dataclass, field
from inspect import Parameter, signature
from math import isfinite
from typing import Callable

from labdojo.simulator.device_commands import DefinedExecutionError

from ..errors import StationFault
from ..move_checks import guard_move_access, require_move_access


# 命令层自己的假设参数，登记在 tools/parameter_registry.py 的 TABLES 里。
STATION_PARAMETERS = {
    "access.action_duration_s": {
        "value": 0.0, "unit": "s", "evidence": "assumption",
        "source": ("no handling time for lids, doors, trays or counterbalances in instrument_assets.toml or the "
                   "simulator; CLI stage 2 design decision of 2026-11-26"),
        "note": "待真机标定；时间窗口接入后会影响样品暴露时长",
        "affects": "命令层开关门盖、托盘和装卸配重动作的名义耗时",
    },
}
ACCESS_FLAGS = ("lid", "door", "hood", "tray")
SEAL_CHECK = "Verify the seal state."
# H4 白名单：Station.workcell_factory 只能交出这里列出的公开工厂（模块名，公开属性名）。
# 只写名字，不在这里导入插件。会话加载时才按名字惰性导入并逐个比对对象身份。
WORKCELL_FACTORIES = (
    # 时间窗口过程需要在构造期装入原型时钟子类。工厂沿用 Workcell.move_plate、device_job 和 settle，调度er 于 2026-11-27 批准。
    ("labdojo.simulator.time_window_workcell", "WORKCELL"),
    # DNA 链在构造后替换积分时钟（设计 §2.0），由 prep_cycler 站点声明，与时间窗口工厂不能同用一个布局（§8 第 12 条）。
    ("labdojo.simulator.dna_chain_workcell", "WORKCELL"),
    # MC3-3a 双座对称转子离心机：仅在布局声明 seats 时启用 DualSeatCentrifugeWorkcell，单座实例返回原生 Workcell。
    ("labdojo.simulator.pellet_devices", "WORKCELL"),
)
# H3：Station.configure 只能改 workflow 的这些键和本设备的布局实例，其余改动在会话加载时报错。
CONFIGURABLE_WORKFLOW = ("plate", "initial_wells", "stocks", "environment", "extra_plates")
# H1：作业进入这些终态时调用一次 StationAction.settle。会话封口的 aborted 不调用。
SETTLED_STATUSES = ("completed", "failed", "cancelled")
# H9：调用层作业记录里表示"已取消"的状态。取消后作业的公开状态记为 cancelled。
STOPPED_STATUSES = ("cancelled", "stopped")
# H9：dry-run 对外部作业附的核对提示，{job} 换成作业句柄。
EXTERNAL_DURATION_CHECK = "Verify the duration and outcome of {job} at runtime."
# H11：dry-run 对转发设置的设备附的核对提示，{device} 换成设备 ID。
SETTINGS_FORWARD_CHECK = "Verify that {device} accepts these settings; the device checks them when they are applied."
# H12：载具公开清单每条记录保留的字段。
LABWARE_FIELDS = ("id", "format", "label", "device", "position", "nominal_volume_ul")
# H13：搬板端点的角色，按这个顺序检查。
MOVE_ROLES = ("source", "target")


def access_duration(values=None):
    """开关门盖、托盘和装卸配重的名义耗时，取登记表的值。"""
    return STATION_PARAMETERS["access.action_duration_s"]["value"]


def _valid_duration(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


@dataclass(frozen=True)
class StationTiming:
    """Nominal duration and a pre-execution bound, in seconds."""

    nominal_s: float
    upper_bound_s: float

    def __post_init__(self):
        if not (_valid_duration(self.nominal_s) and _valid_duration(self.upper_bound_s)
                and self.nominal_s <= self.upper_bound_s):
            raise ValueError("Station timing needs finite nonnegative seconds with nominal_s <= upper_bound_s")


def timing_values(value):
    """Resolve the nominal forecast and duration used for admission."""
    if isinstance(value, StationTiming):
        return value.nominal_s, value.upper_bound_s
    if value is not None and not _valid_duration(value):
        raise ValueError("Station duration must be finite nonnegative seconds")
    return value, value


@dataclass(frozen=True)
class StationAction:
    name: str
    description: str
    synchronous: bool
    category: str = "actions"
    measurement: bool = False
    cancel: str | None = None
    kernel_action: str | None = None
    arguments: Callable | None = None
    validate: Callable | None = None
    needs_plate: bool = True
    allow_faulted: bool = False
    require: Callable | None = None
    start: Callable | None = None
    apply: Callable | None = None
    duration: Callable | None = None
    project: Callable | None = None
    project_end: Callable | None = None
    result: Callable | None = None
    accept: Callable | None = None
    returns_state: tuple = ()
    partial: str | None = None
    preconditions: str = ""
    returns: dict = field(default_factory=dict)
    costs: Callable | None = None
    budget: tuple = ()
    charges: Callable | None = None
    preflight_project: Callable | None = None
    nominal_duration: Callable | None = None
    timing: Callable | None = None
    time_budget_first: bool = False
    settle: Callable | None = None
    allow_running: bool = False
    external: bool = False
    progress_result: str | None = None
    charges_reads: bool = True
    job_status: Callable | None = None
    result_extra: Callable | None = None

    def charge(self, values):
        """准入时扣的计数。"""
        if self.costs is not None:
            return dict(self.costs(values))
        return {"actions": 1, **({"reads": 1} if self.measurement and self.charges_reads else {})}

    def admission(self, values, pricing, view=None):
        """返回 (尝试费, 预留量)。没有 charges 时尝试费取 charge(values)，预留量为 None。"""
        if self.charges is None:
            return self.charge(values), None
        params = signature(self.charges).parameters.values()
        accepts_view = (
            any(param.kind is Parameter.VAR_POSITIONAL for param in params)
            or sum(param.kind in (Parameter.POSITIONAL_ONLY, Parameter.POSITIONAL_OR_KEYWORD) for param in params) >= 3
        )
        attempt, reserve = (self.charges(values, dict(pricing), view) if accepts_view
                            else self.charges(values, dict(pricing)))
        return dict(attempt), dict(reserve)


@dataclass(frozen=True)
class Station:
    asset: str
    actions: dict = field(default_factory=dict)
    access: str | None = None
    explicit_only: bool = False
    settings: tuple | None = None
    manual: Callable | None = None
    unseal_fix: str | None = None
    prepare: Callable | None = None
    setup: Callable | None = None
    recoverable: bool = True
    catalog_entry: Callable | None = None
    public_state: Callable | None = None
    evaluator_state: Callable | None = None
    faults: dict = field(default_factory=dict)
    recover: Callable | None = None
    recover_timing: Callable | None = None
    recover_project: Callable | None = None
    layout_opt_in: bool = False
    configure: Callable | None = None
    workcell_factory: Callable | None = None
    settings_specs: Callable | None = None
    view_jobs: bool = False
    job_record: Callable | None = None
    job_end: Callable | None = None
    stop: Callable | None = None
    advance: Callable | None = None
    settings_source: Callable | None = None
    apply_settings: Callable | None = None
    labware: Callable | None = None
    move_require: Callable | None = None
    reader_kernel: str | None = None
    wavelength_enum: tuple | None = None
    access_duration_s: float | None = None
    secondary_seat_requires_access: bool = False
    # Opt-in instances may publish a bounded subset of their live operator guide.
    instance_actions: tuple[str, ...] = ()
    instance_state_fields: tuple[str, ...] = ()
    allow_plate_device_external: bool = False

    def fault(self, error_id):
        """从本站点的公开登记构造待抛出的故障。"""
        definition = self.faults[error_id]
        return StationFault(error_id, definition["description"], definition["fix"])


def reject(error_id, message, fix):
    raise DefinedExecutionError(error_id, message, fix)


def combined(attempt, reserve):
    """尝试费和预留量按计数器相加。预留量为 None 时就是尝试费。"""
    total = dict(attempt)
    for key, amount in (reserve or {}).items():
        total[key] = total.get(key, 0) + amount
    return total


def require_access(view, flag, is_open, fix):
    """作业或配重动作要求门盖处于指定状态。fix 是英文提示。"""
    if view["state"].get(f"{flag}_open") is not is_open:
        if is_open:
            reject("CommandRejected", f"The {flag} must be open", fix)
        reject("CommandRejected", f"The {flag} is open", fix)


def require_access_change(view, flag, is_open):
    """开关门盖动作要求状态确实会变。重复开或重复关按拒绝处理。"""
    if view["state"].get(f"{flag}_open") is is_open:
        word = "open" if is_open else "closed"
        reject("CommandRejected", f"The {flag} is already {word}",
               f"continue without {'opening' if is_open else 'closing'} it")


def require_setting(view, name, message, fix):
    if name not in view["settings"]:
        reject("SettingRequired", message, fix)


def require_seal(view, sealed, checks, message, fix):
    """要求板的封膜状态。dry-run 里状态未知时只追加核对提示。"""
    state = view["plate"]["sealed"]
    if state is None:
        checks.append(SEAL_CHECK)
    elif state is not sealed:
        reject("CommandRejected", message, fix)


def mark_seal_unknown(view, checks):
    """dry-run：封膜或撕膜作业可能已结束，结果取决于隐藏故障。"""
    view["plate"]["sealed"] = None
    if view["state"].get("plate_id") == view["plate"]["id"]:
        view["state"]["plate_seal"] = "runtime_check"
    checks.append(SEAL_CHECK)


def access_actions(flag, *, apply_open=None, apply_close=None):
    """开关门盖的一对同步动作：open_<flag> 和 close_<flag>。

    重复开关拒绝，设备故障时允许，作业运行中由框架以 DeviceBusy 拒绝。
    读板仪托盘不在 Workcell.device_command 的范围内，要给 apply_open 和 apply_close。
    """
    key = f"{flag}_open"

    def build(is_open, apply):
        verb = "open" if is_open else "close"

        def require(view, values, checks):
            require_access_change(view, flag, is_open)

        def project(view, values, checks):
            view["state"][key] = is_open

        return StationAction(
            name=f"{verb}_{flag}", description=f"{verb} the {flag}", synchronous=True, needs_plate=False,
            allow_faulted=True, require=require, apply=apply, duration=access_duration, project=project,
            returns_state=(key,),
            preconditions=f"no running job and the {flag} {'closed' if is_open else 'open'}",
            returns={key: {"description": f"whether the {flag} is open after the action"}})

    opened, closed = build(True, apply_open), build(False, apply_close)
    return {opened.name: opened, closed.name: closed}


def before_move(session, stations, ends, public_state):
    """显式场景：检查两端端口所属设备的门盖，返回要在搬完后补偿的 (设备, 标志) 列表。

    stations 是 {设备 ID: Station}，只含本场景下生效且有门盖的设备。
    public_state(device) 由调用方提供，返回该设备的公开状态字典。
    """
    flags = {device: station.access for device, station in stations.items()}
    return guard_move_access(session.workcell.ports, ends, flags, public_state, check_access=require_move_access)


def require_move_endpoints(ports, ends, registrations, public_state, checks):
    """H13：按源端、目标端的顺序调用端点设备登记的 move_require。纯函数，真实执行和 dry-run 共用。

    registrations 是 {设备 ID: Station 或 None}，public_state(device) 返回该设备的公开状态字典。
    """
    for role, port in zip(MOVE_ROLES, ends):
        owner = ports[port].get("device")
        station = registrations.get(owner) if owner is not None else None
        if station is not None and station.move_require is not None:
            if "asset_port" in signature(station.move_require).parameters:
                station.move_require(public_state(owner), port, role, checks,
                                     asset_port=ports[port].get("asset_port"))
            else:
                station.move_require(public_state(owner), port, role, checks)


def after_move(session, guarded):
    """内核搬完后会替 agent 关门盖。这里用公开方法恢复成开着，直到 agent 自己关。"""
    for device, flag in guarded:
        obj = session.device_object(device)
        if obj is not None and obj.inspect().get(f"{flag}_open") is False:
            getattr(obj, f"open_{flag}")()
