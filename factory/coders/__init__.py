"""Coder adapters: `get_coder` picks one by `settings.coder`."""

from factory.coders.aider_coder import AiderCoder
from factory.coders.base import CoderAdapter, CoderResult
from factory.coders.openhands_coder import OpenHandsCoder
from factory.config import Settings
from factory.events import RunLog

__all__ = ["AiderCoder", "CoderAdapter", "CoderResult", "OpenHandsCoder", "get_coder"]


def get_coder(settings: Settings, log: RunLog) -> CoderAdapter:
    if settings.coder == "openhands":
        return OpenHandsCoder(settings, log)
    return AiderCoder(settings, log)
