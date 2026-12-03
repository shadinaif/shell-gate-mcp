# Tool settings

The settings the code starts with: an implementation guideline for the tools in [project-setup.md](project-setup.md), which gives the reasons for each. When the code is written, these files are created as shown, and a change to them is a change of its own.

## `tox.ini`

The one entry point a developer and CI both run, holding the list of checks:

```ini
[tox]
envlist = py312, py315, quality

[testenv]
dependency_groups = test
commands =
    pytest --cov shell_gate --cov tests --cov-branch --cov-report term-missing --cov-fail-under=100 {posargs}

[testenv:quality]
dependency_groups = quality
commands =
    flake8 shell_gate tests
    mypy shell_gate
    pycodestyle shell_gate tests
    pylint shell_gate tests
    isort --check-only --diff shell_gate tests
```

- **Coverage covers the tests too,** `--cov tests`, so a test that never runs, such as one whose name `pytest` does not collect, shows as a missed line.
- **`term-missing`** lists the lines not covered next to the percentage, so a failed run says where to look.
- **`py315`** names the newest Python by its version, and moves up in a change of its own each October.

## `setup.cfg`

Every tool that can read `setup.cfg` is configured there, since `flake8` cannot read `pyproject.toml`:

```ini
[isort]
include_trailing_comma = True
indent = '    '
line_length = 120
multi_line_output = 3

[flake8]
max-line-length = 120
ignore = F401,Q003,W504

[pycodestyle]
max-line-length = 120

[pylint.format]
max-line-length = 120

[mypy]
strict = True
warn_unused_configs = True

# One section for each library that ships no type information, by name:
# [mypy-some_library.*]
# ignore_missing_imports = True
```

- **`isort`:** `multi_line_output = 3` with `include_trailing_comma` writes one import per line, each ending with a comma, so adding or removing an import never touches the line above it.
- **`flake8`:** setting `ignore` replaces flake8's default list, which turns `W503` on, so a line in a boolean chain breaks after the operator. `Q003` belongs to the `flake8-quotes` plugin, one of the quality dependencies. `F401`, unused imports, is left to `pylint`, which reports them as `unused-import`.
- **`mypy`:** `strict = True` turns on every strict check at once, including `no_implicit_optional` and `disallow_untyped_defs`, so none needs its own line. `warn_unused_configs` reports a library section whose name matches nothing, such as a misspelled one.

## `.editorconfig`

```ini
root = true

[*]
charset = utf-8
end_of_line = lf
insert_final_newline = true
trim_trailing_whitespace = true

[*.py]
indent_style = space
indent_size = 4
max_line_length = 120
```

- **`end_of_line = lf`,** since a script with Windows line endings breaks when `bash` runs it.

## Not used

- **A global `ignore_missing_imports = True`,** which turns every unknown import, a misspelled one included, quietly into `Any`.
- **`no_implicit_optional = False`,** which lets an argument that defaults to `None` be typed as if it could never be `None`.
- **`pydocstyle`,** whose project was archived in 2023 and gets no more fixes.
- **`[wheel] universal = 1`,** which marks a package as working on Python 2 too.
- **Excluding a `migrations` folder,** from `isort`, `flake8` or `pycodestyle`: the project has no database migrations.
