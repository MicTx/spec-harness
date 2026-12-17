"""Shared execution budgets for Spec Harness and its release tooling."""

from __future__ import annotations

import os

PROJECT_VERIFY_TIMEOUT = 1800


def project_verify_timeout() -> int:
    """Return the operator-overridable project verify budget (SPEC_PROJECT_VERIFY_TIMEOUT)."""
    try:
        value = int(os.environ.get("SPEC_PROJECT_VERIFY_TIMEOUT", ""))
    except ValueError:
        return PROJECT_VERIFY_TIMEOUT
    return value if value > 0 else PROJECT_VERIFY_TIMEOUT
