"""SeqStudio B5 核心设备。读数使用声明的样品组分，耗材按实体进样组结算。"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from itertools import groupby
from math import exp, isfinite
from random import Random
import re
from sys import float_info

from labdojo.simulator import dna_samples as dna, sample_state
from labdojo.simulator.device_commands import DefinedExecutionError, ValidationError
from labdojo.simulator.dna_chain_devices import catalog_entry
from labdojo.simulator.plate_devices import PlateDevice, _set_seal


ASSET = "seqstudio"
_MANUAL = "https://documents.thermofisher.com/TFS-Assets/LSG/manuals/MAN0018646_SeqStudioInstSW_UG.pdf"
_CARTRIDGE = "https://documents.thermofisher.com/TFS-Assets/LSG/manuals/MAN0018448_SeqStudio_v2Cartridge_PI.pdf"
_BIGDYE = "https://documents.thermofisher.com/TFS-Assets/LSG/manuals/MAN1000355-BDTv3-1CycleSeqKit-UG.pdf#page=13"
_DESIGN = "docs/design/dna_chain_design.md §2.6、§3.5 和 T8 的仿真假设，待真机标定"


def _parameter(value, unit, evidence, source, affects):
    return dict(value=value, unit=unit, evidence=evidence, source=source, affects=affects)


PARAMETERS = {
    "seq.run_s": _parameter({"ShortSeq": 1800, "MediumSeq": 2700, "LongSeq": 7200}, "s", "spec",
                            f"MAN0018646 Rev. D 第 156 页表 7，取近似时长。{_MANUAL}#page=156", "分组作业截止"),
    "seq.standard_read_bp": _parameter({"ShortSeq": 350, "MediumSeq": 500, "LongSeq": 800}, "bp", "spec",
                                      f"MAN0018646 Rev. D 第 156 页表 7，前两档为 QV30，LongSeq 为 QV20。"
                                      f"仿真以标准读长作上限。{_MANUAL}#page=156", "模块标准读长"),
    "seq.group_size": _parameter(4, "wells", "spec", f"MAN0018646 Rev. D 第 39 至 40 页。{_MANUAL}#page=40",
                                 "实体进样组与毛细管通道"),
    "seq.long_max_groups": _parameter(12, "injections", "spec",
                                     f"MAN0018646 Rev. D 第 39 页每板最多 48 样品，满组折合 12 次。"
                                     f"仿真以实体组执行此上限。{_MANUAL}#page=39", "LongSeq 排队上限"),
    "seq.min_well_ul": _parameter({"hidi": 10.0, "xterminator": 65.0}, "µL", "spec",
                                  f"MAN0018646 Rev. D 第 39 页各预处理的最低推荐体积。{_MANUAL}#page=39",
                                  "名义孔体积门槛"),
    "seq.stability_hours": _parameter((16, 24), "h", "spec", f"MAN0018646 Rev. D 第 39 页。{_MANUAL}#page=39",
                                      "板上样品稳定期参考范围"),
    "seq.cartridge_limit": _parameter(250, "injections", "spec",
                                      f"MAN0018448 Rev. A.0 第 1 至 2 页，250 次进样对应最多 1,000 个样品。"
                                      f"{_CARTRIDGE}#page=2", "Cartridge v2 按组计次"),
    "seq.cartridge_life_months": _parameter(6, "months", "spec",
                                            f"MAN0018448 Rev. A.0 第 2 页，从首次安装计。{_CARTRIDGE}#page=2",
                                            "Cartridge v2 在机使用期限"),
    "seq.template_ng_by_length": _parameter({"200": (1, 3), "500": (3, 10), "1000": (5, 20), "2000": (10, 40),
                                             "above_2000": (20, 50)}, "ng", "spec",
                                            f"MAN1000355 Rev. B 第 13 页表 2，PCR 产物推荐模板量。"
                                            f"模型把共用端点归到较短一档，低于 100 bp 沿用第一档。{_BIGDYE}",
                                            "模板偏低判定的参考"),
    "seq.cartridge_month_days": _parameter(30, "days", "assumption", _DESIGN, "仿真秒钟中的月长"),
    "seq.septa_shares_sealed_evaporation": _parameter(True, "1", "assumption", "DNA 设计 §7.3 方案 d",
                                                      "septa 复用内核 sealed 蒸发系数"),
    "seq.injection_ul": _parameter(0.05, "µL", "assumption", _DESIGN, "每个参与孔的指令进样量"),
    "seq.injection_gain": _parameter((0.8, 1.0, 1.2), "1", "assumption", _DESIGN, "主信号批次响应"),
    "seq.dye_gain": _parameter((0.8, 1.0, 1.2), "1", "assumption", _DESIGN, "局部染料峰响应"),
    "seq.queue_decay": _parameter((0.0, 0.45, 0.75), "1", "assumption", _DESIGN,
                                  "以稳定期下界为时间尺度的板上信号衰减"),
    "seq.signal_per_product": _parameter(50_000, "RFU µL/pmol", "assumption", _DESIGN, "延伸产物浓度到信号"),
    "seq.signal_limits": _parameter((150, 30_000), "RFU", "assumption", _DESIGN, "低信号与过强信号阈值"),
    "seq.signal_noise_cv": _parameter(0.04, "1", "assumption", _DESIGN, "各色独立的乘性读出扰动"),
    "seq.rfu_resolution": _parameter(25, "RFU", "assumption", _DESIGN, "公开色道信号分辨率"),
    "seq.fraction_noise_sd": _parameter(0.008, "1", "assumption", _DESIGN, "混峰与染料峰的独立测量噪声"),
    "seq.qv_noise_sd": _parameter(0.6, "QV", "assumption", _DESIGN, "不同读段的独立 QV 噪声"),
    "seq.qv_response": _parameter((38.0, 16.0, 24.0, 10.0, 12.0), "QV", "assumption", _DESIGN,
                                   "基线 QV 与混峰、染料、dNTP、等待衰减的扣分"),
    "seq.coverage_response": _parameter((0.54, 0.25, 0.22, 0.25), "1", "assumption", _DESIGN,
                                         "衰减、混峰、染料与 dNTP 对可判读长度的影响"),
    "seq.coverage_noise_sd": _parameter(0.02, "1", "assumption", _DESIGN, "独立于 QV 和 RFU 的判读长度扰动"),
    "seq.front_fraction": _parameter(0.2, "1", "assumption", _DESIGN, "读段前部占比与前部信号在四色摘要中的权重"),
    "seq.interference_scales": _parameter({"primer": 0.15, "dye": 0.08, "dntp": 0.02, "dimer": 1.0,
                                           "plasmid": 0.1}, "mixed", "assumption",
                                          f"{_DESIGN}。XTerminator 处理沿用 4383427 Rev. C 第 3 页所支持的"
                                          "现有 dna_ivt 算子。https://documents.thermofisher.com/TFS-Assets/LSG/"
                                          "manuals/4383427_BDXPurifKit_QR.pdf#page=3",
                                          "引物和染料为 pmol/µL，dNTP 为 mM，二聚体为 ng，质粒为权重"),
}


def _value(name):
    return PARAMETERS[f"seq.{name}"]["value"]


_IDLE = ("idle",)
_STATES = dict.fromkeys(("open_door", "close_door", "load_plate", "unload_plate", "install_cartridge", "run"), _IDLE) | {
    "stop": ("running",), "job_result": ("idle", "running", "faulted"), "recover": ("faulted",),
}
_WELL = re.compile(r"[A-H](?:[1-9]|1[0-2])")
_COLORS = "ACGT"
_NO_READ = dict.fromkeys(("crl_qv20_bp", "mean_qv", "early_mean_qv", "trace_score", "signal_rfu",
                          "mixed_base_fraction", "dye_blob", "identity_to_reference", "coverage_bp", "basecalls"))
_VOLUME_TOLERANCE = 1e-12


class CommandRejected(DefinedExecutionError):
    def __init__(self, message, fix):
        super().__init__("CommandRejected", message, fix)


class _SeptaSeal(str):
    """兼容内核的 sealed 字符串值，实例身份标记一次封口。"""

    __slots__ = ()


def _number(value):
    return type(value) in (int, float) and -float_info.max <= value <= float_info.max


def _well_name(value):
    return isinstance(value, str) and _WELL.fullmatch(value) is not None


well_name = _well_name


def _well_selection(wells):
    if (not isinstance(wells, (tuple, list)) or not wells or not all(map(_well_name, wells))
            or len(set(wells)) != len(wells)):
        raise ValidationError("wells", "Invalid well selection", "Use a nonempty list of distinct 96-well positions")
    return tuple(wells)


def _coordinates(well):
    group, lane = divmod(ord(well[0]) - ord("A"), _value("group_size"))
    return int(well[1:]), group, lane + 1


def _groups(wells):
    return tuple(tuple(group) for _, group in groupby(sorted(wells, key=_coordinates),
                                                     key=lambda well: _coordinates(well)[:2]))


groups = _groups


def _septa_required():
    raise CommandRejected("The sample plate requires pierceable septa", "Remove other seals and apply supported septa")


def _stability(wait_s, decay):
    # 从上机到实际进样的一次闭式结算，与调用者切分时间的方式无关。
    return exp(-decay * (wait_s / (3600 * _value("stability_hours")[0])))


def _invalid_read(status):
    return {"status": status} | _NO_READ


def _bounded(value, high=1.0):
    return min(high, max(0.0, value))


def _response(value, scale):
    return _bounded(1 - 1 / (1 + value / scale))


def _template_threshold(length_bp):
    table = _value("template_ng_by_length")
    return next((table[str(edge)][0] for edge in (200, 500, 1000, 2000) if length_bp <= edge), table["above_2000"][0])


def _read(view, *, nominal_ul, retention, injection_gain, dye_gain, max_bp, reference, rng):
    products = view.concentration(dna.SEQ_PRODUCTS)
    if products <= 0:
        return _invalid_read("no_signal")
    amp = view.concentration(dna.AMPLICON) * nominal_ul
    template = view.concentration(dna.TEMPLATE) * nominal_ul
    scales = _value("interference_scales")
    template_ng = amp + template * scales["plasmid"]
    length_bp = view.property(dna.AMPLICON, "length_bp") or view.property(dna.TEMPLATE, "length_bp") or dna.AMPLICON_BP
    dntp = _response(view.concentration(dna.DNTP), scales["dntp"])
    dntp = max(dntp, _response(view.property(dna.SEQ_PRODUCTS, "residual_dntp_ratio"), 1))
    front = _value("front_fraction")
    low_rfu, high_rfu = _value("signal_limits")
    ideal_rfu = min(products * _value("signal_per_product"), high_rfu * 100)
    response = ideal_rfu * injection_gain * retention * (1 - front * dntp)
    noise_cv = _value("signal_noise_cv")
    channels = tuple(response * max(0.0, rng.gauss(1, noise_cv)) for _ in _COLORS)
    if max(channels) >= high_rfu:
        return _invalid_read("offscale")
    # 将模板参考量归一到 RFU 下限，独立采样模板响应，公开结果只保留判定。
    template_response = min(high_rfu, low_rfu * (template_ng / _template_threshold(length_bp)))
    observed_template_rfu = template_response * max(0.0, rng.gauss(1, noise_cv))
    if min(observed_template_rfu, *channels) < low_rfu:
        return _invalid_read("low_signal")

    target = view.property(dna.SEQ_PRODUCTS, "target_share")
    primers = view.concentration(dna.PRIMER_F) + view.concentration(dna.PRIMER_R)
    primer_mix = _response(primers, scales["primer"])
    nonspecific = _response(view.concentration(dna.NONSPECIFIC), max(view.concentration(dna.AMPLICON), 1e-12))
    mix = 1 - target * (1 - primer_mix) * (1 - nonspecific)
    blob = _response(view.concentration(dna.BIGDYE) * dye_gain, scales["dye"])
    dimer = _response(view.concentration(dna.DIMER) * nominal_ul, scales["dimer"])
    baseline, mix_qv, dye_qv, dntp_qv, age_qv = _value("qv_response")
    qv_sd = _value("qv_noise_sd")
    late_qv = baseline - mix_qv * mix - age_qv * (1 - retention)
    early_qv = _bounded(rng.gauss(late_qv - dye_qv * blob - dntp_qv * max(dntp, dimer), qv_sd), 60)
    late_qv = _bounded(rng.gauss(late_qv, qv_sd), 60)
    nominal_bp = min(max_bp, len(reference), int(view.property(dna.SEQ_PRODUCTS, "mean_length_nt")))
    age_bp, mix_bp, dye_bp, dntp_bp = _value("coverage_response")
    read_fraction = 1 - age_bp * (1 - retention) - mix_bp * mix - dye_bp * blob - dntp_bp * max(dntp, dimer)
    coverage = round(nominal_bp * _bounded(rng.gauss(read_fraction, _value("coverage_noise_sd"))))
    if coverage <= 0:
        return _invalid_read("low_signal")
    early_length = max(1, int(coverage * front))
    mean_qv = (early_length * early_qv + (coverage - early_length) * late_qv) / coverage
    error = 10 ** (-mean_qv / 10) + mix / 2
    calls = "".join(base if rng.random() >= error else rng.choice(_COLORS.replace(base, ""))
                    for base in reference[:coverage])
    identity = sum(a == b for a, b in zip(calls, reference)) / coverage
    fraction_sd = _value("fraction_noise_sd")
    rfu_step = _value("rfu_resolution")
    return {
        "status": "ok", "crl_qv20_bp": (coverage - (early_length if early_qv < 20 else 0)) if late_qv >= 20 else 0,
        "mean_qv": round(mean_qv, 1), "early_mean_qv": round(early_qv, 1),
        "trace_score": round(_bounded(rng.gauss(mean_qv / 40, fraction_sd)), 2),
        "signal_rfu": {color: min(high_rfu, round(channel / rfu_step) * rfu_step)
                       for color, channel in zip(_COLORS, channels)},
        "mixed_base_fraction": round(_bounded(rng.gauss(mix, fraction_sd)), 2),
        "dye_blob": round(_bounded(rng.gauss(blob, fraction_sd)), 2),
        "identity_to_reference": round(identity, 3), "coverage_bp": coverage, "basecalls": calls,
    }


# 清理算子由 DnaChainClock 调用 dna_ivt.XTERMINATOR_CLEANUP。测序只读取洗后残留。
_SEQUENCE = sample_state.Observation("seqstudio_trace", _read, reads=(
    dna.SEQ_PRODUCTS, dna.AMPLICON, dna.TEMPLATE, dna.NONSPECIFIC, dna.DIMER,
    dna.PRIMER_F, dna.PRIMER_R, dna.DNTP, dna.BIGDYE,
))
_reference_rng = Random("SeqStudio synthetic reference")
_REFERENCE = "".join(_reference_rng.choices(_COLORS, k=max(_value("standard_read_bp").values())))
del _reference_rng


@dataclass(frozen=True)
class _Cartridge:
    installed_s: float
    expires_s: float
    remaining: int


@dataclass
class _Run:
    groups: tuple
    duration_s: int
    index: int = 0
    deadline_s: float | None = None
    aliquots: tuple = ()


class SeqStudio(PlateDevice):
    """四毛细管 Sanger 进样与质控仿真，默认判读以合成参考序列为基础。"""

    key = ASSET
    port = "sample_tray"
    access = "door"
    faults = ("capillary_failure",)

    def __init__(self, asset=ASSET, instance=None, *, seed=0, faults=None, clock=None,
                 injection_gain=None, dye_gain=None, queue_decay=None, reference=_REFERENCE,
                 official_ops=False):
        if isinstance(asset, Mapping):
            entry = dict(asset)
        elif asset == ASSET:
            entry = catalog_entry(ASSET)
        else:
            raise ValidationError("asset", "Unknown sequencer asset", "Use seqstudio")
        runtime = entry | {"initial_state": "idle", "commands": {name: {"states": states} for name, states in _STATES.items()},
                           "ports": {self.port: {"accepts": ["microplate_96"], "capacity": 1}}}
        super().__init__(runtime, instance, seed=seed, official_ops=official_ops)
        self.clock = clock
        self._time_s = clock.time_s if clock is not None else 0.0
        if not isinstance(reference, str) or not reference or set(reference) - set(_COLORS):
            raise ValidationError("reference", "Invalid reference sequence", "Use a sequence of A, C, G and T")
        self._reference = reference
        self._seed = seed
        self._injection_gain = self._factor("injection_gain", injection_gain)
        self._dye_gain = self._factor("dye_gain", dye_gain)
        self._queue_decay = self._factor("queue_decay", queue_decay)
        self._closures = {}
        self._source_plates = {}
        self._nominal_ul = {}
        self._loaded_s = None
        self._cartridge = None
        self._run = None
        self._completion_for_stop = None
        self._capillary_faults = {}
        if faults is not None:
            if not isinstance(faults, Mapping):
                raise ValidationError("faults", "Invalid fault schedule", "Use a job number to fault settings mapping")
            for job_number, settings in faults.items():
                if not isinstance(settings, Mapping) or set(settings) - {"name", "group", "channel"}:
                    raise ValidationError("faults", "Invalid fault settings", "Set name, group and channel")
                self.inject_fault(settings.get("name"), job_number=job_number, group=settings.get("group", 1),
                                  channel=settings.get("channel"))
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            self._ops = _ops.seq_init_state(seed, self.id)

    def _check_parameters(self):
        if self.parameters:
            raise ValidationError("parameters", "Unknown sequencer parameter", "Use the supported device settings")

    def _factor(self, name, value):
        choices = _value(name)
        if value is None:
            return self._rng.choice(choices)
        if not _number(value) or not choices[0] <= value <= choices[-1]:
            raise ValidationError("configuration", "Invalid sequencer configuration", "Use a value in the modeled range")
        return float(value)

    def _check_time(self, now_s):
        current = max(self._time_s, self.clock.time_s) if self.clock is not None else self._time_s
        if now_s is None:
            return current
        if not _number(now_s) or now_s < current:
            raise ValidationError("now_s", "Invalid simulation time", "Use a finite time at or after the current clock")
        return float(now_s)

    def _require_state(self, command):
        if self._state not in self._commands[command]["states"]:
            raise CommandRejected(f"{command} is unavailable while the sequencer is {self._state}",
                                  "Check the instrument state")

    def _require_access(self, is_open):
        if self._access_open != is_open:
            status = "open" if is_open else "closed"
            raise CommandRejected(f"The door must be {status}", f"Leave the door {status}")

    require_state = _require_state
    require_access = _require_access

    @property
    def has_loaded_plate(self):
        """进样位是否已装载。"""
        return self._plate is not None

    @property
    def next_deadline_s(self):
        """当前进样组的公开截止时刻，供共享时钟调度使用。"""
        if self._run is not None:
            return self._run.deadline_s
        if self.official_ops and self._active is not None:
            return self._jobs[self._active]["expected_finish_s"]
        return None

    def _has_septa(self, plate):
        closure = self._closures.get(plate.id)
        return closure is not None and closure[0] is plate and closure[1] is plate.seal

    has_septa = _has_septa

    def _extra_view(self):
        septa = self._plate is not None and self._has_septa(self._plate)
        view = {"closure": "septa" if septa else None, "septa": septa,
                "cartridge": vars(self._cartridge).copy() if self._cartridge is not None else None,
                "next_deadline_s": self.next_deadline_s}
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            view["official_ops"] = _ops.seq_public_state(self._ops)
        return view

    def truth(self):
        pending = {number: {group: sorted(channels) for group, channels in groups.items()}
                   for number, groups in self._capillary_faults.items()}
        out = super().truth() | {"injection_gain": self._injection_gain, "dye_gain": self._dye_gain,
                                 "queue_decay": self._queue_decay, "pending_faults": pending}
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            out["official_ops"] = _ops.seq_hidden_state(self._ops)
        return out

    def open_door(self):
        return self._set_access("open_door", True)

    def close_door(self):
        return self._set_access("close_door", False)

    def _set_access(self, command, is_open):
        view = super()._set_access(command, is_open)
        self._completion_for_stop = None
        return view

    def recover(self):
        view = super().recover()
        self._completion_for_stop = None
        return view

    def _check_labware(self, plate):
        if getattr(plate, "format", None) not in self._accepts or not isinstance(getattr(plate, "id", None), str):
            raise ValidationError("plate", "Invalid sample plate", "Use a compatible microplate_96")
        try:
            self._check_plate(plate)
        except (AttributeError, TypeError, ValueError, OverflowError):
            raise ValidationError("plate", "Invalid sample plate", "Use a compatible microplate_96") from None

    check_labware = _check_labware

    def apply_septa(self, plate):
        """把已揭膜孔板登记成 septa，复用内核 sealed 状态及其蒸发率。"""
        self._require_state("load_plate")
        if getattr(plate, "seal", None) not in ("none", None):
            _septa_required()
        self._check_labware(plate)
        token = _SeptaSeal("sealed")
        _set_seal(plate, token)
        self._closures[plate.id] = (plate, token)
        self._completion_for_stop = None

    def remove_septa(self, plate):
        self._require_state("unload_plate")
        self._check_labware(plate)
        if not self._has_septa(plate):
            _septa_required()
        _set_seal(plate, "none")
        del self._closures[plate.id]
        self._completion_for_stop = None

    def load_plate(self, plate, *, nominal_well_ul=None):
        """名义体积由工作站交接，独立夹具可用装载时的体积建立名义账。"""
        self._require_state("load_plate")
        self._require_access(True)
        if self._plate is not None:
            raise CommandRejected("The sample tray already holds a plate", "Unload the seated plate first")
        if hasattr(plate, "id") and hasattr(plate, "seal") and not self._has_septa(plate):
            _septa_required()
        self._check_labware(plate)
        nominal = ({name: max(0.0, well.volume_ul - well.droplet_ul) for name, well in plate.wells.items()}
                   if nominal_well_ul is None else nominal_well_ul)
        if not isinstance(nominal, Mapping) or any(not _well_name(name) or not _number(volume) or volume < 0
                                                   for name, volume in nominal.items()):
            raise ValidationError("nominal_well_ul", "Invalid nominal volumes", "Use finite nonnegative well volumes")
        self._nominal_ul = dict(nominal)
        self._loaded_s = self._time_s = self._check_time(None)
        self._plate = plate
        self._completion_for_stop = None
        return self.inspect()

    def unload_plate(self):
        if self._plate is None:
            raise CommandRejected("No sample plate is seated", "Load a sample plate first")
        plate = super().unload_plate()
        self._nominal_ul = {}
        self._loaded_s = None
        self._completion_for_stop = None
        return plate

    def install_cartridge(self, *, remaining=None, expires_s=None, now_s=None):
        """安装一支 v2。可从已知包装有效期或既有计数初始化仿真。"""
        now_s = self._check_time(now_s)
        limit = _value("cartridge_limit")
        remaining = limit if remaining is None else remaining
        if type(remaining) is not int or not 0 <= remaining <= limit:
            raise ValidationError("remaining", "Invalid cartridge count", "Use an integer within the v2 capacity")
        life_s = _value("cartridge_life_months") * _value("cartridge_month_days") * 86400
        deadline = now_s + life_s
        if not isfinite(deadline) or deadline <= now_s:
            raise ValidationError("now_s", "Invalid cartridge installation time", "Use a representable installation time")
        if expires_s is not None and not _number(expires_s):
            raise ValidationError("expires_s", "Invalid expiration time", "Use a finite simulation timestamp")
        self._require_state("install_cartridge")
        self._require_access(True)
        if expires_s is not None and expires_s <= now_s:
            raise CommandRejected("The cartridge has expired", "Install an unexpired cartridge v2")
        self.advance_to(now_s)
        self._cartridge = _Cartridge(now_s, min(deadline, expires_s) if expires_s is not None else deadline, remaining)
        self._completion_for_stop = None
        if self.official_ops:
            self._ops["polymer_primed"] = False
            self._ops["spatially_calibrated"] = False
        return self.inspect()

    def prime_polymer(self, *, duration_s=120.0, now_s=None):
        from labdojo.simulator import dna_qc_official_ops as _ops
        return _ops.seq_start_prime_polymer(self, duration_s=duration_s, now_s=now_s)

    def spatial_calibration(self, *, duration_s=90.0, now_s=None):
        from labdojo.simulator import dna_qc_official_ops as _ops
        return _ops.seq_start_spatial_calibration(self, duration_s=duration_s, now_s=now_s)

    def preheat_oven(self, *, target_temperature_c=60.0, duration_s=90.0, now_s=None):
        from labdojo.simulator import dna_qc_official_ops as _ops
        return _ops.seq_start_preheat_oven(self, target_temperature_c=target_temperature_c,
                                           duration_s=duration_s, now_s=now_s)

    def standby(self, *, now_s=None):
        from labdojo.simulator import dna_qc_official_ops as _ops
        return _ops.seq_standby(self, now_s=now_s)

    def cancel(self, *, now_s=None):
        from labdojo.simulator import dna_qc_official_ops as _ops
        return _ops.seq_cancel(self, now_s=now_s)

    def inject_fault(self, name, *, job_number=None, group=1, channel=None):
        number = len(self._jobs) + 1 if job_number is None else job_number
        if name != "capillary_failure":
            raise ValidationError("fault", "Unknown sequencer fault", "Use capillary_failure")
        if type(number) is not int or number <= len(self._jobs):
            raise ValidationError("job_number", "Invalid fault job number", "Use a future job number")
        if type(group) is not int or not 1 <= group <= 96 // _value("group_size"):
            raise ValidationError("group", "Invalid group index", "Use the one-based group index in the job")
        if type(channel) is not int or not 1 <= channel <= _value("group_size"):
            raise ValidationError("channel", "Invalid capillary", "Select a channel from 1 to 4")
        self._capillary_faults.setdefault(number, {}).setdefault(group, set()).add(channel)
        self._completion_for_stop = None

    def run(self, wells, module="ShortSeq", *, preparation="hidi", now_s=None):
        return self._submit(_well_selection(wells), module, preparation, now_s)

    def _submit(self, wells, module, preparation, now_s):
        modules = _value("run_s")
        if not isinstance(module, str) or module not in modules:
            raise ValidationError("module", "Unknown sequencing module", "Use ShortSeq, MediumSeq or LongSeq")
        minima = _value("min_well_ul")
        if not isinstance(preparation, str) or preparation not in minima:
            raise ValidationError("preparation", "Unknown sample preparation", "Use hidi or xterminator")
        groups = _groups(wells)
        now_s = self._check_time(now_s)
        duration_s = modules[module]
        end_s = now_s + duration_s * len(groups)
        if not isfinite(end_s) or now_s + duration_s <= now_s:
            raise ValidationError("now_s", "Invalid job finish time", "Use a representable job start time")
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            _ops.seq_require_ready(self, allow_standby=False, need_cartridge=False, now_s=now_s)
        self._require_state("run")
        self._require_access(False)
        if self._plate is None:
            raise CommandRejected("No sample plate is seated", "Load a sample plate")
        if not self._has_septa(self._plate):
            _septa_required()
        if module == "LongSeq" and len(groups) > _value("long_max_groups"):
            raise CommandRejected("LongSeq exceeds the injection group limit", "Select at most 12 physical groups")
        cartridge = self._cartridge
        if cartridge is None or now_s + duration_s * (len(groups) - 1) >= cartridge.expires_s:
            raise CommandRejected("The cartridge is unavailable or expires before injection",
                                  "Install an unexpired cartridge v2")
        if cartridge.remaining < len(groups):
            raise CommandRejected("The cartridge has insufficient injections", "Install a cartridge with enough injections")
        for name in wells:
            if self._nominal_ul.get(name, 0.0) + _VOLUME_TOLERANCE < minima[preparation]:
                raise CommandRejected(f"Well {name} has insufficient nominal liquid", "Prepare the well to the sample volume minimum")

        params = {"wells": list(wells), "module": module, "preparation": preparation,
                  "effective_module": f"{module}_BDX" if preparation == "xterminator" else module,
                  "groups": [list(group) for group in groups]}
        job_id = self._start_job("run", now_s, end_s - now_s, params)
        self._completion_for_stop = None
        job = self._jobs[job_id]
        self._source_plates[job_id] = self._plate
        job["result"] = {"groups_completed": 0, "wells": {}}
        self._truth[job_id].update(injections=[], capillary_failures={})
        self._run = _Run(groups, duration_s)
        self._start_group(now_s)
        return job_id

    def _start_group(self, started_s):
        run, plate = self._run, self._plate
        requested = _value("injection_ul")
        aliquots, volumes, well_volumes = [], {}, {}
        with self._sync_clock(started_s):
            changes = {}
            for name in run.groups[run.index]:
                well = plate.wells.get(name)
                well_volumes[name] = well.volume_ul if well is not None else 0.0
                drawable = max(0.0, well.volume_ul - well.droplet_ul) if well is not None else 0.0
                volume = min(requested, drawable)
                sample = None
                if volume > 0.0:
                    fraction = volume / well.volume_ul
                    kept, taken = sample_state.remove_fraction(well, fraction)
                    changes[name] = replace(kept, volume_ul=max(well.droplet_ul, well.volume_ul - volume),
                                            dye_nmol=well.dye_nmol * (1 - fraction))
                    sample = replace(well, volume_ul=volume, droplet_ul=0.0,
                                     dye_nmol=well.dye_nmol * fraction, components=taken)
                nominal = self._nominal_ul[name]
                volumes[name] = volume
                aliquots.append((name, sample, nominal))
            plate.wells.update(changes)
        for name in volumes:
            self._nominal_ul[name] = max(0.0, self._nominal_ul[name] - requested)
        self._cartridge = replace(self._cartridge, remaining=self._cartridge.remaining - 1)
        self._truth[self._active]["injections"].append({"started_s": started_s, "actual_ul": volumes,
                                                        "well_volume_ul": well_volumes,
                                                        "waiting_s": started_s - self._loaded_s})
        run.aliquots = tuple(aliquots)
        # 直接从作业起点算截止，避免逐组累加造成不同的时间舍入。
        run.deadline_s = self._jobs[self._active]["started_s"] + run.duration_s * (run.index + 1)

    def _settle_group(self, job):
        run = self._run
        number = len(self._jobs)
        group = run.index + 1
        truth = self._truth[job["job_id"]]
        faults = self._capillary_faults.get(number, {}).pop(group, ())
        if faults:
            truth["capillary_failures"][group] = sorted(faults)
        retention = _stability(truth["injections"][run.index]["waiting_s"], self._queue_decay)
        module = job["parameters"]["module"]
        results = job["result"]["wells"]
        for name, sample, nominal in run.aliquots:
            if sample is None or _coordinates(name)[2] in faults:
                results[name] = _invalid_read("no_signal")
                continue
            rng = Random(f"{self._seed!r}/{self.id}/{number}/{name}")
            obs = _SEQUENCE.observe(sample, nominal_ul=nominal, retention=retention,
                                    injection_gain=self._injection_gain, dye_gain=self._dye_gain,
                                    max_bp=_value("standard_read_bp")[module], reference=self._reference, rng=rng)
            if self.official_ops:
                from labdojo.simulator import dna_qc_official_ops as _ops
                obs = _ops.seq_degrade_read(self, obs)
            results[name] = obs
        job["result"]["groups_completed"] = group

    def advance_to(self, now_s):
        now_s = self._check_time(now_s)
        job = self._jobs.get(self._active)
        if job is not None and self._run is None and self.official_ops:
            truth = self._truth[job["job_id"]]
            end_s = truth["fault_s"] if truth["fault_s"] is not None else job["expected_finish_s"]
            if now_s >= end_s:
                if self.clock is not None and self.clock.time_s < end_s:
                    self.clock.advance_to(end_s)
                from labdojo.simulator import dna_qc_official_ops as _ops
                _ops.seq_settle_official_job(self, job, end_s, cancelled=False, error=truth["fault"])
        elif job is not None:
            while (deadline := self.next_deadline_s) <= now_s:
                if self.clock is not None and deadline < self.clock.time_s:
                    raise CommandRejected("A sequencing deadline has been skipped", "Advance the sequencer before the shared clock")
                if self.clock is not None:
                    self.clock.advance_to(deadline)
                self._settle_group(job)
                if self._run.index + 1 == len(self._run.groups):
                    self._finish_run(job, deadline, "completed")
                    break
                self._run.index += 1
                self._start_group(deadline)
        if self.clock is not None and self.clock.time_s < now_s:
            self.clock.advance_to(now_s)
        self._time_s = now_s
        if self._completion_for_stop is not None and now_s > self._completion_for_stop[1]:
            self._completion_for_stop = None
        return self.inspect()

    def _finish_run(self, job, now_s, status):
        self._capillary_faults.pop(len(self._jobs), None)
        getattr(self, "_clock_marks", {}).pop(job["job_id"], None)
        job.update(status=status, finished_s=now_s, elapsed_s=now_s - job["started_s"])
        self._run = None
        self._state = "idle"
        self._active = None
        self._completion_for_stop = (job["job_id"], now_s) if status == "completed" else None

    def stop(self, *, now_s=None):
        now_s = self._check_time(now_s)
        # 末组同刻完成后的回执只可由 stop 消费一次。
        completion = self._completion_for_stop
        if completion is not None and completion[1] == now_s:
            self._completion_for_stop = None
            return self.job_result(completion[0])
        self._require_state("stop")
        job_id = self._active
        # 先处理同刻截止和下一组进样，再中止尚在运行的组。
        self.advance_to(now_s)
        if self._active is not None:
            self._finish_run(self._jobs[job_id], now_s, "stopped")
        self._completion_for_stop = None
        return self.job_result(job_id)

    def job_result(self, job_id):
        if not isinstance(job_id, str) or job_id not in self._jobs:
            raise ValidationError("job", "Unknown sequencing job", "Use an issued job ID")
        return super().job_result(job_id)

    def analyze(self, job):
        record = self.job_result(job)
        if record["status"] == "running":
            raise CommandRejected("The sequencing job is still running", "Wait for the job or stop it")
        return {"job_id": job, "plate_id": record["plate_id"], "status": record["status"]} | record["result"]

    def reinject(self, job, wells, *, module=None, now_s=None):
        wells = _well_selection(wells)
        record = self.analyze(job)
        if any(name not in record["wells"] for name in wells):
            raise CommandRejected("The selected wells have no settled injection", "Select wells settled in the source job")
        parameters = self._jobs[job]["parameters"]
        if self._plate is not self._source_plates[job]:
            raise CommandRejected("The source job used a different plate", "Load the source plate")
        return self._submit(wells, parameters["module"] if module is None else module,
                            parameters["preparation"], now_s)
