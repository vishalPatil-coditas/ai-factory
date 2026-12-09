"""Shared exception type."""


class FactoryError(Exception):
    """A user-facing factory failure (bad config, proxy down, invalid LLM output)."""
