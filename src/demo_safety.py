"""Configuration guard for synthetic portfolio seed entry points."""

import os


def require_demo_environment() -> None:
    """Fail before touching the database if a seed could enable live effects."""
    if os.environ.get("FLOWOPS_ENVIRONMENT", "development").lower() != "development":
        raise ValueError("Demo seeding requires an isolated development environment.")
    for adapter in ("ACTION", "AUTOMATION", "AI"):
        if os.environ.get(f"FLOWOPS_{adapter}_ADAPTER", "simulated").lower() != "simulated":
            raise ValueError(f"Demo seeding requires the simulated {adapter.lower()} adapter.")
