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

GitHub Actions runs them on every push to `main` and on pull requests
(`.github/workflows/tests.yml`), twice: with `requirements_test.txt` (the newest
Home Assistant that `pytest-homeassistant-custom-component` supports) and with
`requirements_test_min.txt` (the oldest supported release, see `hacs.json`), so
the tests catch both breaking changes and use of too-new APIs.
