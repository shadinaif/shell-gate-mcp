# Code style

The rules the code is written to: an implementation guideline beside [tool-settings.md](tool-settings.md), which sets up the tools that check some of them. They apply to every line of code, test and comment in this repository.

## Comments and docstrings

- **Prose wraps at the same width as the code, 120, never narrower.** Comments and docstrings wrapped at 79 or 80 make a file read like two documents.
- **A module docstring is one line.** Detail belongs on the function or class it describes.
- **Code never cites a planning document.** No review row such as `C5`, no decision number and no doc file name in a comment, a docstring or a test: numbers change, and a reader of the code may not have the docs. State the reasoning instead, such as "a job that never started has no exit code", not "see decision 42". Commit messages and pull request descriptions may cite them.

## Trailing commas and line breaks

- **A bracketed construct split across lines ends its last item with a comma:** calls, lists, dicts, tuples and imports alike, single items too. Adding or reordering an item then never touches the line above it, so a diff shows only what changed.

  ```python
  run_job(
      job_id, timeout_s=600,      # yes
  )
  run_job(
      job_id, timeout_s=600       # no
  )
  ```

- **Parentheses that group an expression take no trailing comma,** such as a multi-line boolean `return` or a wrapped `with`: there are no items to separate.
- **A line break in a boolean chain goes after the operator,** `x and` at the end of a line, never `and x` at the start of the next. `flake8` enforces it, with `W503` on and `W504` allowed.

## Tests

1. **A test's docstring starts with `Verify that`,** those literal words.
2. **Explanation goes in the docstring, not in comments in the body.** The body reads as setup, action and assertion.
3. **An assert message beats a comment about the assert.** The message reaches whoever sees the failure; a comment does not.
4. **A test uses a bare `assert`,** never `self.assertEqual`, `assertIn` or `assertRaises`, including in a plain `pytest` class used only to group tests and share a `setup_method`.
5. **A test covers the positive case too.** A test that only asserts a refusal is satisfied by code that refuses everything, which in a gate is the bug that hides best.

**Why:** a failing test is usually read by someone who did not write it, looking at a one-line failure summary. The docstring and the assert message are the only two things that reach them.
