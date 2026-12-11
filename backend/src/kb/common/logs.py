"""进程启动时的日志装配。

uvicorn 只配置 uvicorn.*、arq 只配置 arq：两边都不碰 root，应用侧的 log.info
（能力探测、关键路径耗时）默认被 WARNING 吞掉，所以这里统一接管一次。
"""

import logging

# httpx 每个出站请求都打 INFO，接管 root 后会把 ES / 模型调用刷满屏
_NOISY = ("httpx", "httpcore")


def setup_logging() -> None:
    """幂等：root 已有 handler 时 basicConfig 不做改动，重复调用安全。"""
    logging.basicConfig(level=logging.INFO)
    for name in _NOISY:
        logging.getLogger(name).setLevel(logging.WARNING)
