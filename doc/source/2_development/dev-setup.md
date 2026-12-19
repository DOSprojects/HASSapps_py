# Development setup (Python on Windows)

## Installing Python and the project

1. Install Python 3.13 or newer (the container uses 3.13).
2. Create the virtual environment in the project root and install the project with its extras:

   ```text
   cd D:\prj\dev_pc\hassapps_py
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install -e ".[test,dev,docs,deploy]"
   ```

   | Extra | Contents |
   |---|---|
   | `test` | `pytest` and `pytest-asyncio`. |
   | `dev` | `ruff` (format and lint) and `pyright` (types). |
   | `docs` | Sphinx, the Read the Docs theme and MyST for these pages. |
   | `deploy` | `paramiko`, used by the deploy scripts in `scripts/`. |

3. In VS Code, select the `.venv` interpreter (`.vscode/settings.json` already points to it) and use the Python profile with the Python, Pylance and Ruff extensions.

## Tools

- **Tests:** `pytest`, configured in `pyproject.toml` (`tests/`). The VS Code task `Tests: pytest` runs them.
- **Format and lint:** `ruff`, with two-space indentation and a line length of 180. Format on save is on.
- **Types:** `pyright` (basic mode) over `base`, `project` and `tests`. Pylance uses the same engine in the editor, so the Pylint extension is disabled for this workspace.
- **Documentation:** the VS Code task `Docs: sphinx html`, or `doc\make.bat html`, see [Documentation](#documentation).

## Documentation

```text
.venv\Scripts\python.exe -m pip install -e ".[docs]"
cd doc
make.bat html
```

The result is in `doc\build\html`. The API reference is generated from the docstrings at build time, so a new module or class shows up without a change to the sources of this documentation.

## Problem: an Application Control or Smart App Control block

### Symptom

Windows blocks a compiled library of a package, for example in `tests/integrations/test_oauth2.py`, which cannot be collected because `cryptography` cannot load its `_rust` extension.

### Cause

Windows 11 **Smart App Control** or an Application Control policy blocks unsigned or untrusted native `.dll` or `.pyd` files. Pure Python code is not affected; packages with a native part, such as `cryptography`, can be.

### Options

| Option | Consequence |
|---|---|
| Run the OAuth2 tests only in the container or on another machine | Reversible. The rest of the suite runs locally: `pytest --ignore=tests/integrations/test_oauth2.py`. |
| Use WSL2 (Ubuntu) | The policy does not apply. Needs a Linux setup and the VS Code WSL extension. |
| Turn Smart App Control off | Everything works. It cannot be turned on again without resetting Windows. |

The block is environmental; it is not a problem in the code.
