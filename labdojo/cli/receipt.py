"""为命令的公开投影生成 JSON 或文本回执。"""

from copy import deepcopy
import json


EXIT_OK = 0
EXIT_VALIDATION_ERROR = 2
EXIT_EXECUTION_ERROR = 3
EXIT_INTERNAL_ERROR = 4
EXIT_COMMUNICATION_ERROR = 5
EXIT_UNSUPPORTED_ACTION = 6


def _normalize_zero(value):
    if type(value) is float and value == 0:
        return 0.0
    if isinstance(value, dict):
        return {key: _normalize_zero(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize_zero(item) for item in value]
    return value


def canonical_json(obj: object) -> str:
    """生成紧凑、键排序的 JSON，保留 Unicode 字符并拒绝非有限数。"""
    return json.dumps(_normalize_zero(obj), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


class Receipt:
    """保存命令核心已完成公开投影的回执，供客户端或日志读取。"""

    def __init__(self, payload: dict, exit_code: int):
        self._payload = deepcopy(payload)
        self._exit_code = exit_code
        self._payload["ok"] = self.ok

    @property
    def exit_code(self) -> int:
        return self._exit_code

    @property
    def ok(self) -> bool:
        return self.exit_code == EXIT_OK

    def to_dict(self) -> dict:
        return deepcopy(self._payload)

    def to_json(self) -> str:
        return canonical_json(self._payload)

    def to_text(self) -> str:
        lines = ["OK" if self.ok else "ERROR"]
        for name, value in sorted(self._payload.items()):
            if name != "ok":
                lines.append(f"{name}={canonical_json(value)}")
        return "\n".join(lines)
