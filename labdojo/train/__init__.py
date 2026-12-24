"""本地训练接口。导入基础环境无需安装计算框架。"""

from .env import EpisodeSpec, TrainEnv
from .rewards import verify_reward

__all__ = ["EpisodeSpec", "TrainEnv", "verify_reward"]
