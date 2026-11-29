"""Make the integration importable in tests.

The repository root is the integration package itself (it is copied to
custom_components/perific), so it is loaded under the name
`perific_integration` to make its relative imports work.
"""
import importlib.util
import os
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

if ROOT not in sys.path:
    sys.path.append(ROOT)

if "perific_integration" not in sys.modules:
    spec = importlib.util.spec_from_file_location(
        "perific_integration",
        os.path.join(ROOT, "__init__.py"),
        submodule_search_locations=[ROOT],
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["perific_integration"] = module
    spec.loader.exec_module(module)


# Home Assistant's test harness loads custom integrations from a
# `custom_components` package. Expose the repository root as
# custom_components/perific in a temporary folder.
_HA_ROOT = tempfile.mkdtemp(prefix="perific-ha-")
os.makedirs(os.path.join(_HA_ROOT, "custom_components"))
open(os.path.join(_HA_ROOT, "custom_components", "__init__.py"), "w").close()
os.symlink(ROOT, os.path.join(_HA_ROOT, "custom_components", "perific"))
sys.path.insert(0, _HA_ROOT)


import asyncio  # noqa: E402

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _keep_an_event_loop():
    """Plain tests use asyncio.run(), which leaves no current event loop;
    newer pytest-asyncio / Home Assistant fixtures expect one."""
    yield
    policy = asyncio.get_event_loop_policy()
    try:
        policy.get_event_loop()
    except RuntimeError:
        policy.set_event_loop(policy.new_event_loop())
