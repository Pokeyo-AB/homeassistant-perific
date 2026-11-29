# Tests

Unit tests for the Perific integration: the API client, the device model,
setup wiring, and the energy statistics import.

## Running

From the repository root, in a virtualenv:

```bash
pip install -r requirements_test.txt
cd tests
python -m pytest -q
```

Run pytest from this folder: `tests/pytest.ini` holds the settings, and
`conftest.py` loads the repository root (which is the integration package
itself) as `perific_integration`, so its relative imports work.

GitHub Actions runs the same on every push to `main` and on pull requests
(`.github/workflows/tests.yml`). `requirements_test.txt` pins Home Assistant to
the oldest supported release (see `hacs.json`), so the tests catch use of newer
APIs.
