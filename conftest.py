"""Pytest setup for every run that uses the root pytest config (backend tests, bundles without their own)."""

import importlib.util

# The strict-mock guard lives in lfx; root-config runs without lfx (the scripts/ci and scripts/gp jobs)
# have no component tests to guard. src/lfx and bundles with their own config load it with -p.
if importlib.util.find_spec("lfx") is not None:
    pytest_plugins = ["lfx.testing.strict_mocks"]
