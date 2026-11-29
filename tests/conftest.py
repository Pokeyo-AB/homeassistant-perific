"""Make the integration importable in tests.

The repository root is the integration package itself (it is copied to
custom_components/perific), so it is loaded under the name
`perific_integration` to make its relative imports work.
"""
import importlib.util
import os
import sys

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
