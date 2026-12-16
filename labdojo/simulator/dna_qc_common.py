"""DNA QC 设备共享的参数表、校验与旧模块路径。"""

from math import isfinite
from sys import float_info, modules
from types import FunctionType, MappingProxyType

from labdojo.simulator import dna_samples as dna
from labdojo.simulator.device_commands import DefinedExecutionError


_FACADE_MODULE = "labdojo.simulator.dna_qc_devices"


def _legacy_module(symbol):
    """保留迁出对象和类方法的 pickle 路径。"""
    defining_module = symbol.__module__
    symbol.__module__ = _FACADE_MODULE
    if isinstance(symbol, type):
        for member in vars(symbol).values():
            if isinstance(member, (classmethod, staticmethod)):
                member = member.__func__
            if isinstance(member, FunctionType) and member.__module__ == defining_module:
                member.__module__ = _FACADE_MODULE
    return symbol


_DESIGN = "docs/design/dna_chain_design.md"
_MANUAL = "Agilent D0002110, https://www.agilent.com/cs/library/usermanuals/public/Fragment_Analyzer_system_manual_D0002110.pdf"
_DNA = "Agilent SD-AT000136, https://www.agilent.com/cs/library/usermanuals/public/quick-guide-dnf-477-hs-small-fragment-kit-SD-AT000136.pdf"
_RNA = "Agilent SD-AT000131, https://www.agilent.com/cs/library/usermanuals/public/quick-guide-dnf-471-rna-kit-SD-AT000131.pdf"
_RNA_NEW = ("Agilent D0118111, https://www.agilent.com/cs/library/usermanuals/public/"
            "quick-guide-dnf-471-rna-kit-IVT-mRNA-D0118111.pdf#page=1")
_RNA_LADDER = ("Agilent 5994-5927EN 第 5 页图 4, https://www.agilent.com/cs/library/technicaloverviews/public/"
               "technical-overview-best-practices-for-analysis-of-in-vitro-transcription-rna_5994-5927en_agilent.pdf#page=5")
_ARRAY = ("Agilent Capillary Array Installation 第 1 页, https://community.agilent.com/cfs-file/__key/"
          "docpreview-s/00-00-00-37-48/New-Capillary-array-Installation-and-operation-steps.pdf#page=1")
_PROSIZE = ("Agilent D0002111 Rev. D（05/2025）第 57 至 58 页, https://www.agilent.com/cs/library/usermanuals/public/"
            "ProSize%20data%20analysis%20software%20user%20manual_D0002111_Rev_B.pdf#page=57")


@_legacy_module
def _parameter(value, unit, evidence, source, affects):
    return dict(value=value, unit=unit, evidence=evidence, source=source, affects=affects)


_QUBIT_GUIDE = ("Thermo Fisher MAN0018186 Rev. B.0, https://assets.thermofisher.com/TFS-Assets/LSG/"
                "manuals/MAN0018186_Qubit_Flex_Fluorometer_UG.pdf")
_QUBIT_DNA_GUIDE = ("Thermo Fisher MAN0017455 Rev. C.0, https://documents.thermofisher.com/TFS-Assets/LSG/"
                    "manuals/MAN0017455_Qubit_1X_dsDNA_HS_Assay_Kit_UG.pdf")
_QUBIT_RNA_GUIDE = ("Thermo Fisher MAN0002327 Rev. B.0, https://documents.thermofisher.com/TFS-Assets/LSG/"
                    "manuals/Qubit_RNA_HS_Assay_UG.pdf")


_DEFAULT_PARAMETERS = {
    "fa.run_s": _parameter((2400, 2700), "s", "spec",
                           f"DNF-477 见 {_DNA} 第 1 页。DNF-471 见 {_RNA} 第 6 页旧版 IVT 方法。"
                           f"新版 {_RNA_NEW} 第 1 页列 40 min。模型按设计 §2.5 固定旧版 45 min。", "作业截止"),
    "fa.range_dna": _parameter((50, 1500), "bp", "spec", f"{_DNA} 第 1 页", "DNA 定尺范围"),
    "fa.range_rna": _parameter((200, 6000), "nt", "spec", f"{_RNA} 第 6 页", "RNA 定尺范围"),
    "fa.ladder_dna_bp": _parameter((50, 100, 150, 200, 250, 300, 400, 500, 600, 700, 800, 900, 1000), "bp",
                                   "spec", f"{_DNA} 第 6 页 DNA Ladder result", "DNA 校准锚点"),
    "fa.ladder_rna_nt": _parameter((200, 500, 1000, 1500, 2000, 3000, 4000, 6000), "nt",
                                   "spec", _RNA_LADDER, "RNA 校准锚点"),
    "fa.marker_dna_bp": _parameter((35, 2000), "bp", "assumption",
                                   f"{_DNA} 第 6 页图示上下峰，标记的位置由模型选取", "DNA 图谱两端标记"),
    "fa.marker_rna_nt": _parameter((15, 8000), "nt", "assumption",
                                   f"{_RNA} 第 7 页确认 15 nt 下标。模型增设上参照以提供统一观测", "RNA 图谱两端标记"),
    "fa.condition_s": _parameter(360, "s", "spec", f"{_MANUAL} 印刷第 77 页图 40，两个启用步骤共 6 min",
                                 "阵列默认调理时间"),
    "fa.array_lifetime_recommendation": _parameter((700, 1000), "array cycles", "spec", _ARRAY, "阵列建议更换范围"),
    "fa.array_injections_max": _parameter(1000, "array cycles", "assumption",
                                           f"{_ARRAY}。模型把建议范围上端作为硬互锁", "累积并行进样次数上限"),
    "fa.capacity": _parameter(96, "capillaries", "spec", f"{_MANUAL} 印刷第 18、24 至 25 页",
                               "并行通道数与样品板按行编号"),
    "fa.injection_ul": _parameter(0.05, "µL", "assumption", f"{_DESIGN} §2.5、§3.4，待实测", "每孔进样扣样量"),
    "fa.injection_event": _parameter("run start", "-", "assumption", f"{_DESIGN} §2.5、S14",
                                      "作业启动后立即进样一次并保存读数输入，两个故障在截止点报告"),
    "fa.gel_runs": _parameter(12, "run equivalents", "assumption", f"{_DESIGN} §2.5，待真机标定",
                               "每瓶的模拟余量，调理和分离各计一次"),
    "fa.buffer_runs": _parameter(12, "run equivalents", "assumption", f"{_DESIGN} §2.5，待真机标定",
                                  "缓冲液板供分离使用的次数"),
    "fa.marker_plate_runs": _parameter(12, "run equivalents", "assumption",
                                        f"{_DESIGN} §2.5。{_MANUAL} 印刷第 22 页说明定量方法使用 M 盘冲洗",
                                        "标记物及冲洗板的作业计数"),
    "fa.dna_in_rna_method_factor": _parameter(0.7, "1", "assumption", f"{_DESIGN} §3.4", "RNA 法下 DNA 表观质量响应"),
    "fa.dna_lod_ng_ul": _parameter(0.0005, "ng/µL prepared", "assumption",
                                  f"{_DNA} 第 1 页给输入浓度量程。此为假设的板内浓度检出门槛", "DNA 峰检出"),
    "fa.rna_lod_ng_ul": _parameter(1 / 12, "ng/µL prepared", "assumption",
                                   f"{_RNA} 第 5 至 6 页输入 LOD 1 ng/µL，按样品占总量 1/12 近似折算", "RNA 峰检出"),
    "fa.dna_trace_width": _parameter((0.02, 0.04), "log-size SD", "assumption",
                                    f"{_DNA} 第 1 页短阵列分辨率，图谱峰宽为仿真假设", "DNA 图谱峰宽"),
    "fa.dna_width_boundary_bp": _parameter(900, "bp", "spec", f"{_DNA} 第 1 页", "DNA 图谱峰宽的分段界限"),
    "fa.rna_trace_width": _parameter(0.04, "log-size SD", "assumption",
                                    f"{_DESIGN} §7.4，RNA 分辨率待标定", "RNA 图谱峰宽"),
    "fa.detector_limit_rfu": _parameter(60000, "RFU", "assumption",
                                       f"{_DNA} 第 6 页 Troubleshooting 的片段峰高建议上限。模型对两方法采用此截顶值",
                                       "饱和标志与截顶"),
    "fa.response_rfu_per_ng_ul": _parameter((1_000_000, 6_000), "RFU/(ng/µL prepared)", "assumption",
                                            f"{_DESIGN} §3.5、§5.1 B-14，待按各方法的板内浓度标定",
                                            "DNA 和 RNA 的峰高及表观峰面积比例"),
    "fa.marker_response_rfu": _parameter(1000, "RFU/(unit/µL)", "assumption",
                                         f"{_DESIGN} §3.5，待标定", "标记峰高及对数尺寸轴上的峰面积"),
    "fa.trace_points": _parameter(128, "points", "assumption", f"{_DESIGN} §2.5，模型显示分辨率",
                                  "对数尺寸网格点数，另外保留峰顶"),
    "fa.capillary_efficiency": _parameter((0.7, 0.98, 1.0), "1", "assumption",
                                          f"{_DESIGN} §5.1 B-15，按种子抽取明显、近零和无效应档", "通道强度"),
    "fa.size_offset": _parameter((-0.04, -0.005, 0.0, 0.005, 0.04), "log-size", "assumption",
                                  f"{_DESIGN} §5.1 B-15，待标定", "隐藏迁移偏移"),
    "fa.size_stretch": _parameter((0.96, 0.995, 1.0, 1.005, 1.04), "1", "assumption",
                                   f"{_DESIGN} §5.1 B-15，待标定", "隐藏迁移伸缩"),
    "fa.detector_gain": _parameter((0.8, 0.98, 1.0, 1.02, 1.2), "1", "assumption",
                                    f"{_DESIGN} §5.1 B-15，待标定", "全阵列强度响应"),
    "fa.calibration_noise_log_sd": _parameter(0.002, "log-size", "assumption",
                                              f"{_DESIGN} §3.5、§5.1 B-14，待标定", "梯标残差和校准后的尺差"),
    "fa.signal_noise_cv": _parameter(0.01, "1", "assumption",
                                     f"{_DESIGN} §5.1 B-14，待标定", "通道与标记峰的独立乘性噪声"),
    "fa.digits": _parameter(6, "decimal places", "assumption",
                             f"{_DESIGN} §5.1 B-14，仿真回执序列化精度", "返回的尺寸、浓度、峰面积和图谱"),
    "fa.smear": _parameter("inclusive peak centers", "-", "assumption",
                           f"{_PROSIZE}。用区间内的检出峰中心近似积分", "以全部可报告峰为分母重算区间比例"),
    "qubit.capacity": _parameter(
        8, "tubes", "spec", f"{_QUBIT_RNA_GUIDE} 第 4 页，Q33252 管条",
        "A1 至 H1 管位"),
    "qubit.acquisition_s": _parameter(
        3, "s", "spec", f"{_QUBIT_GUIDE} 印刷第 42 页，Run Samples（PDF 第 44 页）",
        "管条并行采集的截止时间"),
    "qubit.ws_total_ul": _parameter(
        200, "µL", "spec", f"{_QUBIT_RNA_GUIDE} 第 5 页",
        "标称标准管总体积与量程参考体积。样本按实测管的总液量换算"),
    "qubit.std_ul": _parameter(
        10, "µL", "spec", f"{_QUBIT_RNA_GUIDE} 第 5 页",
        "以标准原液浓度计算校准锚点"),
    "qubit.standard_ng_ul": _parameter(
        (0, 10), "ng/µL", "spec", f"{_QUBIT_DNA_GUIDE} 第 1 页表 1。{_QUBIT_RNA_GUIDE} 第 1 页",
        "Standard #1 与 Standard #2 标称原液浓度"),
    "qubit.sample_ul": _parameter(
        (1, 20), "µL", "spec", f"{_QUBIT_DNA_GUIDE} 第 1 页。{_QUBIT_RNA_GUIDE} 第 6 页",
        "输入的原样加样量范围"),
    "qubit.range_dna": _parameter(
        (0.2, 100), "ng/tube", "spec", f"{_QUBIT_DNA_GUIDE} 第 1 页，固定 Rev. C.0 的核心量程",
        "DNA 法的定量范围"),
    "qubit.range_rna": _parameter(
        (4, 200), "ng/tube", "spec", f"{_QUBIT_RNA_GUIDE} 第 1 页",
        "RNA 法的定量范围"),
    "qubit.selectivity": _parameter(
        "dsDNA HS prefers dsDNA; RNA HS prefers RNA", "direction", "spec",
        f"{_QUBIT_DNA_GUIDE} 第 6 页图 2。{_QUBIT_RNA_GUIDE} 第 3 页图 2",
        "两种方法对目标与错配核酸的响应排序"),
    "qubit.response": _parameter(
        ((1.0, 0.01, 0.03, 0.02, 0.0), (0.05, 0.01, 1.0, 0.01, 0.0)), "relative RFU", "assumption",
        f"{_DESIGN} §3.5、§5.1 B-16。两行依次为 DNA 法和 RNA 法，列按双链 DNA、"
        "DNase 片段、RNA、ssDNA 引物、游离核苷酸的顺序分组。干扰表只支持定性判断",
        "由各组分质量计算与检测方法相关的表观质量"),
    "qubit.min_incubation_s": _parameter(
        120, "s", "spec", f"{_QUBIT_RNA_GUIDE} 第 2 页",
        "混匀后的建议等待时间，用作仿真结合速率的标定参考"),
    "qubit.stable_s": _parameter(
        10800, "s", "spec", f"{_QUBIT_RNA_GUIDE} 第 2 页。{_QUBIT_DNA_GUIDE} 第 1 页",
        "室温荧光稳定期参考。核心模型暂不计算光降解"),
    "qubit.binding_k_per_s": _parameter(
        (0.025, 0.03837641821656743, 0.055), "1/s", "assumption",
        f"{_DESIGN} §5.1 B-16，120 s 时中间档约达 99%，各档需用时间梯度标定",
        "混匀后荧光结合的趋近速度"),
    "qubit.grid_s": _parameter(
        1, "s", "assumption", f"{_DESIGN} §2.4 和项目规则 S18",
        "以仿真零时刻为锚点的结合及温热暴露观测步长"),
    "qubit.dark_rfu": _parameter(
        10, "RFU", "assumption", f"{_DESIGN} §3.5，待用空白管标定",
        "光学背景"),
    "qubit.gain": _parameter(
        2, "RFU/(ng/mL)", "assumption", f"{_DESIGN} §3.5，待用标准稀释梯度标定",
        "低浓度荧光响应斜率"),
    "qubit.curvature_ng_ml": _parameter(
        5000, "ng/mL", "assumption", f"{_DESIGN} §5.1 B-16。{_QUBIT_RNA_GUIDE} 第 2 页图 1"
        "说明使用曲线拟合，函数和曲率由模型选取",
        "可逆的轻度凹形荧光响应"),
    "qubit.standard_factor": _parameter(
        (0.88, 0.99, 1.0, 1.01, 1.12), "1", "assumption", f"{_DESIGN} §4.3、§5.1 B-15",
        "按方法及种子抽取标准 #2 的批次偏差"),
    "qubit.working_solution_factor": _parameter(
        (0.85, 0.99, 1.0, 1.01, 1.15), "1", "assumption", f"{_DESIGN} §4.3、§5.1 B-15",
        "按方法及种子抽取工作液有效荧光增益"),
    "qubit.salt_quench_per_m": _parameter(
        (0.0, 0.10, 1.8), "1/M", "assumption", f"{_DESIGN} §5.1 B-16。{_QUBIT_RNA_GUIDE} 第 4 页表 1"
        "提供基质耐受背景，仿真系数及高盐外推需独立标定",
        "按管内盐浓度衰减染料信号"),
    "qubit.warm_drift_fraction": _parameter(
        (0.0, 0.01, 0.18), "1", "assumption", f"{_QUBIT_RNA_GUIDE} 第 2 至 3 页，数值为设计假设",
        "管条在腔内持续停留时的最大信号降幅"),
    "qubit.warm_tau_s": _parameter(
        90, "s", "assumption", f"{_QUBIT_RNA_GUIDE} 第 2 至 3 页，待用连续采集标定",
        "一次连续落位期间温热效应的时间常数"),
    "qubit.noise_cv": _parameter(
        0.01, "1", "assumption", f"{_DESIGN} §3.5、§5.1 B-14",
        "逐管 RFU 的独立乘性噪声"),
    "qubit.liquid_floor_ul": _parameter(
        1e-9, "µL", "assumption", f"{_DESIGN} §2.4，数值容差",
        "忽略干管或仅有挂壁液滴形成的浮点残余液柱"),
    "qubit.range_relative_tol": _parameter(
        1e-12, "1", "assumption", f"{_DESIGN} §3.5，数值容差",
        "防止曲线运算的浮点舍入使量程端点被错误排除"),
    "qubit.calibration_min_span": _parameter(
        0.01, "fraction of nominal standard RFU span", "assumption", f"{_DESIGN} §2.4，待标定",
        "排除不能提供可辨标准间距的实测校准"),
}
_DEFAULT_PARAMETERS = MappingProxyType({
    name: MappingProxyType(spec) for name, spec in _DEFAULT_PARAMETERS.items()
})


def _reset_parameters():
    """新建参数表，使退出中的补丁只还原旧表或旧条目。"""
    global PARAMETERS
    PARAMETERS = {name: dict(spec) for name, spec in _DEFAULT_PARAMETERS.items()}


_reset_parameters()

_ROWS = "ABCDEFGH"
_DNA_COMPONENTS = (dna.AMPLICON, dna.NONSPECIFIC, dna.DIMER, dna.TEMPLATE)


@_legacy_module
class CommandRejected(DefinedExecutionError):
    def __init__(self, message, fix):
        super().__init__("CommandRejected", message, fix)


@_legacy_module
def _number(value):
    if type(value) not in (int, float):
        return False
    facade = modules.get(_FACADE_MODULE)
    limit = getattr(facade, "float_info", float_info).max
    return -limit <= value <= limit and getattr(facade, "isfinite", isfinite)(value)
