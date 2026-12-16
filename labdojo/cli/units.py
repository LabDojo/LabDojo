"""按公开参数规格换算命令行数值。

| 内核单位 | 可接受的后缀 |
| --- | --- |
| µL、mL | nL、uL、µL、μL、mL、L |
| s、ms | ms、s、min、h |
| rpm | rpm、RPM |
| °C | C、°C |
| ×g | g、xg、×g |
| nm、mm、cm | nm、um、µm、μm、mm、cm、m |
| µL/s、mL/min | uL/s、µL/s、μL/s、mL/s、uL/min、µL/min、μL/min、mL/min |
| °C/s、°C/min | C/s、°C/s、C/min、°C/min |
| Hz、RFU、%、其他单位 | 规格原样声明的后缀 |
| 无单位（空、1 或 -） | 仅裸数字 |

同一行的单位按量纲换算。裸数使用参数声明的单位。先按十进制系数换算，
再按最邻近值转为二进制 float，正好等距时取偶数。除时间外不做定点舍入。
参数的整数约束、范围和枚举由调用方按公开规格校验。

时间规则。声明为时间单位（ms、s、min、h）的参数和设置，以及 wait 的时长和 --max，
用 Decimal 按字面十进制（JSON 里的 float 按最短十进制表示）换算成微秒，
必须是 1 µs 的整数倍；会话账本只记整数微秒。

| 来源 | 规则 |
| --- | --- |
| 命令行给出的时间（声明为时间单位的参数和设置，以及 wait 的时长和 --max） | 换算成微秒后必须是整数；非整数微秒作为 ValidationError 拒绝，fix 给出不带空格且满足公开界限的邻值，或给出对应的合法边界值 |
| 非零但绝对值小于 1 µs（含换算下溢为 0）的时间 | 作为参数错误拒绝，fix 写明最小合法正时长，例如 0.000001s |
| 内核算出的浮点时点（同步动作结束、读板与成像作业到期、中途故障） | 按该 float 的精确二进制值取最邻近整微秒，正好一半时取偶数 |
| 整数微秒交给内核或写入回执 | float(Decimal(n) / 10**6)，即最邻近的 float |
| 场景的 time_s 上限 | 目标微秒数 n 满足 n / 10**6 <= 上限才准入 |

账本时点和单个时间参数都不超过 MAX_TIME_US（10**8 s），超出的时间参数作为
参数错误拒绝。在这个范围内相邻 float 的间距远小于 1 µs，整数微秒换成 float
再换回来得到原值。
"""

from decimal import (
    Context, Decimal, DecimalException, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, localcontext,
)
from math import isfinite
import re

from labdojo.simulator.device_commands import ValidationError


_QUANTITY = re.compile(r"(?P<number>[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)"
                       r"\s*(?P<suffix>.*)")
_TIME_SCALES = {"ms": "0.001", "s": "1", "min": "60", "h": "3600"}
_SCALES = (
    {"nL": "0.001", "µL": "1", "mL": "1000", "L": "1000000"},
    _TIME_SCALES,
    {"nm": "1", "µm": "1000", "mm": "1000000", "cm": "10000000", "m": "1000000000"},
    {"µL/min": "1", "µL/s": "60", "mL/min": "1000", "mL/s": "60000"},
    {"°C/min": "1", "°C/s": "60"},
)
_ALIASES = {
    "uL": "µL", "μL": "µL", "um": "µm", "μm": "µm",
    "uL/s": "µL/s", "μL/s": "µL/s", "uL/min": "µL/min", "μL/min": "µL/min",
    "C": "°C", "C/s": "°C/s", "C/min": "°C/min",
    "RPM": "rpm", "xg": "×g",
}
_UNITLESS = (None, "", "1", "-")
MICROSECONDS_PER_SECOND = 10 ** 6
MIN_TIME_US = 1
# 10**8 s 处相邻 float 相距约 1.5e-8 s，比半个分辨率小一个量级以上。
MAX_TIME_US = 10 ** 14
_TIME_UNITS = {unit: int(Decimal(scale) * MICROSECONDS_PER_SECOND) for unit, scale in _TIME_SCALES.items()}
_PRECISION = 800
_NO_TIME_NEIGHBORS = "no valid neighbors available"


def _exact(digits=0):
    return localcontext(Context(prec=max(_PRECISION, digits + 20), rounding=ROUND_HALF_EVEN))


def _whole(value: Decimal, rounding=ROUND_HALF_EVEN) -> int:
    with _exact(max(0, value.adjusted()) + len(value.as_tuple().digits)):
        return int(value.to_integral_value(rounding=rounding))


def to_seconds(microseconds: int) -> float:
    """整数微秒对应的最邻近 float 秒数。内核时点和公开秒数都由它给出。"""
    with _exact(len(str(abs(microseconds)))):
        return float(Decimal(microseconds) / MICROSECONDS_PER_SECOND)


def to_microseconds(seconds: float) -> int:
    """float 秒数的精确二进制值所对应的最邻近整微秒，正好一半时取偶数。"""
    if type(seconds) not in (int, float) or not isfinite(seconds):
        raise ValueError("Time must be a finite number of seconds")
    with _exact():
        return _whole(Decimal(seconds) * MICROSECONDS_PER_SECOND)


def limit_microseconds(limit_s) -> int:
    """满足 n / 10**6 <= limit_s 的最大整数微秒 n。"""
    with _exact():
        return _whole(Decimal(str(limit_s)) * MICROSECONDS_PER_SECOND, ROUND_FLOOR)


def remaining_seconds(limit_s, now_us: int) -> float:
    """上限与账本时点的精确差，最后才舍入成 float。"""
    with _exact():
        return float(max(Decimal(0), Decimal(str(limit_s)) - Decimal(now_us) / MICROSECONDS_PER_SECOND))


def _convert(number: Decimal, suffix: str, unit: str | None) -> Decimal | None:
    if not suffix:
        return number
    unit = _ALIASES.get(unit, unit)
    if unit in _UNITLESS:
        return None
    suffix = _ALIASES.get(suffix, suffix)
    if suffix == unit or (suffix == "g" and unit == "×g"):
        return number
    for scales in _SCALES:
        if unit in scales and suffix in scales:
            # 精度覆盖 float 舍入中点及输入的有效位，避免分母含 3 时提前舍入。
            precision = max(800, len(number.as_tuple().digits) + 20)
            with localcontext(Context(prec=precision, rounding=ROUND_HALF_EVEN)):
                return (number * Decimal(scales[suffix])) / Decimal(scales[unit])
    return None


def _format_time_us(us: int, per_unit: int, declared_unit: str) -> str:
    """将整微秒数格式化为不带空格的命令行时间 token。"""
    # min 和 h 的换算可能产生循环小数。此时用秒保留原微秒数。
    if (declared_unit == "min" and us % 3) or (declared_unit == "h" and us % 9):
        per_unit, declared_unit = MICROSECONDS_PER_SECOND, "s"
    with _exact(len(str(abs(us))) + 20):
        value = Decimal(us) / per_unit
        text = format(value.normalize(), "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return f"{text}{declared_unit}"


def _min_valid_us(
    per_unit: int, minimum: float | int | None, exclusive_minimum: float | int | None,
) -> tuple[int, bool]:
    """根据公开下限计算最小合法整微秒数，同时保证不推荐负数邻值。"""
    has_bound = minimum is not None or exclusive_minimum is not None
    lower = 0
    if minimum is not None:
        with _exact():
            bound = int((Decimal(str(minimum)) * per_unit).to_integral_value(rounding=ROUND_CEILING))
        lower = max(lower, bound)
    if exclusive_minimum is not None:
        with _exact():
            bound = int((Decimal(str(exclusive_minimum)) * per_unit).to_integral_value(rounding=ROUND_FLOOR)) + 1
        lower = max(lower, bound)
    return lower, has_bound


def _max_valid_us(
    per_unit: int, maximum: float | int | None, exclusive_maximum: float | int | None,
) -> int:
    """计算同时满足公开上限和账本范围的最大整微秒数。"""
    upper = MAX_TIME_US
    with _exact():
        if maximum is not None:
            upper = min(upper, _whole(Decimal(str(maximum)) * per_unit, ROUND_FLOOR))
        if exclusive_maximum is not None:
            upper = min(upper, _whole(Decimal(str(exclusive_maximum)) * per_unit, ROUND_CEILING) - 1)
    return upper


def _neighbor_fix(low_us, min_us, max_us, has_minimum, per_unit, unit):
    if min_us > max_us:
        return _NO_TIME_NEIGHBORS
    candidates = [_format_time_us(us, per_unit, unit) for us in (low_us, low_us + 1) if min_us <= us <= max_us]
    if len(candidates) == 2:
        return f"nearest valid values: {', '.join(candidates)}"
    if candidates:
        return f"nearest valid value: {candidates[0]}"
    if low_us > max_us:
        return f"maximum valid value: {_format_time_us(max_us, per_unit, unit)}"
    if has_minimum:
        return f"minimum valid value: {_format_time_us(min_us, per_unit, unit)}"
    return _NO_TIME_NEIGHBORS


def parse_quantity(
    value: object,
    unit: str | None,
    *,
    parameter: str = "value",
    minimum: float | int | None = None,
    exclusive_minimum: float | int | None = None,
    maximum: float | int | None = None,
    exclusive_maximum: float | int | None = None,
) -> float:
    """将数字或带后缀的数值文字换成规格指定单位的有限 float。时间单位必须是 1 µs 的整数倍。"""
    fix = "give a finite number" if unit in _UNITLESS else f"give a finite number in {unit}"
    invalid = ValidationError(parameter, f"{parameter} must be a finite number", fix)
    suffix = ""
    try:
        if isinstance(value, str):
            match = _QUANTITY.fullmatch(value.strip())
            if match is None:
                raise invalid
            number = Decimal(match["number"])
            suffix = match["suffix"]
        elif type(value) is int:
            number = Decimal(value)
        elif type(value) is float:
            number = Decimal(str(value))
        else:
            raise invalid
        if not number.is_finite():
            raise invalid
        converted = _convert(number, suffix, unit)
        if converted is None:
            raise ValidationError(parameter, f"{parameter} has an unsupported unit suffix", fix)
        result = float(converted)
        if not isfinite(result):
            raise invalid
        declared_unit = _ALIASES.get(unit, unit)
        per_unit = _TIME_UNITS.get(declared_unit)
        if per_unit is not None and number != 0:
            input_unit = _ALIASES.get(suffix, suffix) if suffix else declared_unit
            input_per_unit = _TIME_UNITS[input_unit]
            with _exact(max(0, number.adjusted(), converted.adjusted()) + len(number.as_tuple().digits) + 20):
                ticks = number * input_per_unit
                whole = ticks.to_integral_value(rounding=ROUND_FLOOR)
                if not MIN_TIME_US <= abs(ticks) <= MAX_TIME_US or ticks != whole:
                    min_us, has_bound = _min_valid_us(per_unit, minimum, exclusive_minimum)
                    max_us = _max_valid_us(per_unit, maximum, exclusive_maximum)
                    if abs(ticks) < MIN_TIME_US:
                        min_positive = max(MIN_TIME_US, min_us)
                        hint = (f"give at least {_format_time_us(min_positive, per_unit, declared_unit)}"
                                if min_positive <= max_us else _NO_TIME_NEIGHBORS)
                        raise ValidationError(parameter, f"{parameter} is shorter than the 1 us time resolution", hint)
                    if abs(ticks) > MAX_TIME_US:
                        hint = (f"give at most {_format_time_us(max_us, per_unit, declared_unit)}"
                                if min_us <= max_us else _NO_TIME_NEIGHBORS)
                        raise ValidationError(parameter, f"{parameter} is outside the representable simulation time", hint)
                    hint = _neighbor_fix(int(whole), min_us, max_us, has_bound, per_unit, declared_unit)
                    raise ValidationError(
                        parameter,
                        f"{parameter} must be an integer multiple of 1 us",
                        f"{parameter} must be a whole number of microseconds; {hint}",
                    )
                result = float(whole / Decimal(per_unit))
    except (DecimalException, OverflowError, ValueError):
        raise invalid from None
    if not isfinite(result):
        raise invalid
    return 0.0 if result == 0 else result
