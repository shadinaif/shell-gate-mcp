# Project setup

## Python

- **Python 3.12 or newer.** It is the system Python on Ubuntu 24.04 LTS, and it gets security fixes until October 2028.
- **The tests run on the lowest supported version and the newest,** so a feature from a newer Python cannot slip in unnoticed. The newest is named by its version in `tox.ini`, such as `py315`, and `tox-uv` fetches it when it is missing, so it is the same Python on every laptop and in CI. When a new Python is released, each October, the name moves up in a change of its own.

## Installing

shell-gate-mcp is published on PyPI and installed as a tool of its own:

```
uv tool install shell-gate-mcp
uv tool install 'shell-gate-mcp[telegram,slack]'   # with approval channels
```

- **`uv` brings its own Python** when the system has no recent one, as on macOS, so nothing has to be installed first.
- **The tool gets its own isolated environment,** so its libraries never clash with anything else on the laptop.
- **The command lands at `~/.local/bin/shell-gate`** on both systems, which is the path the service files use.
- **`pipx install shell-gate-mcp` works the same way,** for anyone who already uses `pipx`.
- **A plain `pip install` into the system Python is discouraged.** Ubuntu, Debian and Homebrew's Python refuse it as an externally managed environment; forcing past that, or using `sudo pip`, can break packages the system itself depends on, mix the layer's libraries with other tools' versions, and leave files owned by root. `pip` inside a virtual environment is fine.

## The MCP SDK

The server is built on the official `mcp` Python SDK, using its low-level server, and serves the Streamable HTTP transport.

- **The official SDK** is maintained with the protocol, so it follows each revision of the spec first, including the `instructions` the server sends when a client connects.
- **The low-level server** lets the layer hand over its own JSON Schemas exactly, with `additionalProperties: false` at every level, rather than schemas generated from Python types.
- **Streamable HTTP** is the protocol's current transport for a server reached over the network, as the VM reaches the laptop.
- **The SDK never decides who gets in.** `allow_from`, the `Origin` check, the token check and TLS run in front of it, before any request reaches its handlers.

## Dependencies

Development uses `uv`, the same tool the engineer installs with.

- **`pyproject.toml` lists the dependencies,** and a committed `uv.lock` pins every version, including the libraries they depend on, so every developer and every CI run uses the same ones.
- **One tool** for the Python versions the tests run on, the virtual environment, the lock and the build.
- **The lock changes only on purpose,** with `uv lock --upgrade` in a change of its own, never as a side effect of other work. A library update reaches the layer only when someone chooses it.
- **The published package states version ranges, not the lock,** so an install can still pick up security fixes in the libraries.

## Tests and quality checks

`tox`, with the `tox-uv` plugin, is the one entry point: a developer runs it before pushing, and CI runs exactly the same command. The list of checks lives in `tox.ini` only.

```ini
[tox]
envlist = py312, py315, quality

[testenv]
dependency_groups = test
commands =
    pytest --cov --cov-branch --cov-fail-under=100 {posargs}

[testenv:quality]
dependency_groups = quality
commands =
    flake8 shell_gate tests
    mypy shell_gate
    pycodestyle shell_gate tests
    pylint shell_gate tests
    isort --check-only --diff shell_gate tests
```

- **`pytest`** runs the tests, in the style the test rules ask for: a plain `assert` with a message, and a docstring that starts with "Verify that".
- **Coverage is 100%, branches included,** and the run fails below it. The layer is a gate, so an untested branch is a check nobody has seen work. A line that truly cannot be tested is marked on its own, with a reason.
- **The quality tools** are `flake8`, `mypy`, `pycodestyle`, `pylint` and `isort --check-only`, and every one of them must pass. `pydocstyle` is not used: its project was archived in 2023 and gets no more fixes.
- **Their versions come from `uv.lock`,** through dependency groups in `pyproject.toml`, like every other dependency.
- **The line width is 120** in every tool's configuration and in `.editorconfig`. A line break in a boolean chain goes after the operator: `W503` is enforced and `W504` allowed.
- **`uv run pytest`** stays for the quick loop on a single test.

### `setup.cfg`

The tools' settings live in `setup.cfg`, because `flake8` cannot read `pyproject.toml`:

```ini
[isort]
include_trailing_comma = True
indent = '    '
line_length = 120
multi_line_output = 3

[flake8]
max-line-length = 120
ignore = F401,Q003,W504

[mypy]
strict = True
warn_unused_configs = True

# One section for each library that ships no type information, by name:
# [mypy-some_library.*]
# ignore_missing_imports = True
```

- **`isort`** writes one import per line with a trailing comma, the style the code rules ask for.
- **`flake8`**: setting `ignore` replaces flake8's default list, which turns `W503` on, so a line in a boolean chain breaks after the operator. `Q003` comes from the `flake8-quotes` plugin, which is one of the quality dependencies. `F401`, unused imports, is left to `pylint`, which reports them as `unused-import`.
- **`mypy` runs in strict mode** on `shell_gate`: every function is typed, nothing turns quietly into `Any`, and `None` must be handled before a value is used. In a gate, an unchecked `None` is a crash at best and a skipped check at worst. Starting strict on an empty project costs almost nothing; turning it on later means fixing every file at once.
- **No global `ignore_missing_imports`.** A library without type information gets a section of its own, by name, so a misspelled import never turns quietly into `Any`.
- **The tests are not type-checked strictly,** since fixtures and fakes would need many annotations for little gain.
