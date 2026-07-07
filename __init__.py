"""AstrBot plugin for Anhui University information queries."""

from pathlib import Path

from astrbot.api import logger

log = logger

Root: Path = Path(__file__).parent
DATA_DIR: Path = Root / "data"

_ENABLE_REPLY = True


def is_reply_enabled() -> bool:
    return bool(_ENABLE_REPLY)
