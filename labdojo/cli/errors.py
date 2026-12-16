"""将命令异常映射成公开的 SiLA 错误字段和退出码。"""

from labdojo.simulator.device_commands import (
    DEVICE_ERRORS,
    UNDEFINED_ERROR,
    DefinedExecutionError,
    FrameworkError,
    UndefinedExecutionError,
    ValidationError,
)

from .receipt import (
    EXIT_EXECUTION_ERROR,
    EXIT_INTERNAL_ERROR,
    EXIT_UNSUPPORTED_ACTION,
    EXIT_VALIDATION_ERROR,
)


SAFE_RUNTIME_MESSAGE = UNDEFINED_ERROR


class UnsupportedAction(Exception):
    """公开命令面不支持此动作。"""

    def __init__(self, message="This action is not supported.", fix="choose an action listed by describe"):
        super().__init__(message)
        self.fix = fix


class SessionSealed(Exception):
    """会话已在交卷时封口。"""


class StationFault(Exception):
    """站点声明的 CLI 故障，独立于仿真器错误登记。"""

    def __init__(self, error_id, description, fix):
        super().__init__(description)
        self.error_id = error_id
        self.fix = fix


EXECUTION_REJECTIONS = (DefinedExecutionError, StationFault)


def error_payload(exc: Exception) -> tuple[int, dict]:
    """返回固定的公开字段，未提供的可选字段为 None。"""
    fields = {"error_id": None, "parameter": None, "fix": None}
    if isinstance(exc, UnsupportedAction):
        return EXIT_UNSUPPORTED_ACTION, {
            **fields, "class": FrameworkError.kind, "error_id": "UnsupportedAction",
            "fix": exc.fix, "message": str(exc),
        }
    if isinstance(exc, SessionSealed):
        return EXIT_EXECUTION_ERROR, {
            **fields, "class": FrameworkError.kind, "error_id": "SessionSealed",
            "message": "The session is sealed.",
        }
    if isinstance(exc, StationFault):
        return EXIT_EXECUTION_ERROR, {
            **fields, "class": DefinedExecutionError.kind, "error_id": exc.error_id,
            "fix": exc.fix, "message": str(exc),
        }
    if isinstance(exc, (ValidationError, DefinedExecutionError, FrameworkError)):
        details = exc.payload()
        error_id = details.get("error_id", details.get("error_type"))
        fix = details.get("fix")
        if fix is None and error_id in DEVICE_ERRORS:
            fix = DEVICE_ERRORS[error_id]["fix"]
        return (EXIT_VALIDATION_ERROR if isinstance(exc, ValidationError) else EXIT_EXECUTION_ERROR), {
            "class": details["type"], "error_id": error_id, "parameter": details.get("parameter"),
            "fix": fix, "message": details["message"],
        }
    # UndefinedExecutionError 的内部文本也可能包含实现细节。
    return EXIT_INTERNAL_ERROR, {**fields, "class": UndefinedExecutionError.kind, "message": SAFE_RUNTIME_MESSAGE}
