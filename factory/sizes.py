"""The size of a run: one choice at the start that sets how much planning and time the run gets.

A size only sets how many features, how much time and whether a person approves the plan. Which checks run on the code
(secrets, the destructive-operation guard, hold-out tests, security, house standards) is never a matter of size.
"""

from typing import Any

from factory.config import Settings
from factory.schemas import ManagerPlan

# `standard` is empty on purpose: a standard run is what factory.toml says. The numbers of `fix` and `large` are first
# guesses, to be set from the trial runs.
SIZES: dict[str, dict[str, Any]] = {
    "fix": {"max_features": 1, "run_budget_s": 3600, "feature_budget_s": 1800, "approval": "off"},
    "standard": {},
    "large": {"max_features": 8, "run_budget_s": 21600, "feature_budget_s": 2400, "approval": "required"},
}


def apply_size(settings: Settings, size: str) -> None:
    """Set what `size` stands for, over what factory.toml says. Raises ValueError for an unknown size."""
    if size not in SIZES:
        raise ValueError(f"unknown size {size!r}; use one of: {', '.join(SIZES)}")
    for key, value in {**SIZES[size], "size": size}.items():
        setattr(settings, key, value)


def feature_limit(settings: Settings) -> int:
    """The most features the Manager may return. A `fix` lets it return as many as a large run would: told "at most
    1" it would squeeze the work into one feature, and nobody would see that the work is bigger than a fix."""
    return SIZES["large"]["max_features"] if settings.size == "fix" else settings.max_features


def too_big(settings: Settings, plan: ManagerPlan) -> str:
    """Why this plan does not fit a `fix`, naming its features and what to do; "" when it fits."""
    if settings.size != "fix" or len(plan.features) <= settings.max_features:
        return ""
    names = "; ".join(f"{f.id}: {' '.join(f.title.split())}" for f in plan.features)
    return (f"This work needs {len(plan.features)} features, and a fix run builds only {settings.max_features}. Start "
            f"a new run with --size standard (on the New run page: Size, standard). The features: {names}.")
