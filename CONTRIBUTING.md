# Contributing

Contributions, bug reports, and feature proposals are welcome.

## Development Setup

`logtap` uses only the Python standard library (>= 3.11), so no virtual environment or third-party dependencies are required to run tests.

```bash
git clone <repo-url>
cd logtap
PYTHONPATH=src python -m unittest discover -s tests -v
```

On Windows PowerShell:

```powershell
$env:PYTHONPATH = "src"
py -m unittest discover -s tests -v
```

## Guidelines

1. Keep runtime dependencies empty; everything in `src/logtap` must run on Python 3.11+ standard library alone.
2. Add unit tests covering new DSL operators, parsers, or statistical edge cases under `tests/`.
3. Preserve streaming behavior for stateless stages (`where`, `eval`, `select`, `exclude`, `dedup`, `limit`).
4. Keep public interfaces typed (`py.typed`).
