"""Tests for argument validators: the process, its clean environment, its limits and the `UsedBy` guard."""
import json
import textwrap
import time

import psutil
import pytest

from shell_gate.packs.catalog import find_command, pack_hash
from shell_gate.packs.validators import run_validator
from shell_gate.paths import FIXED_PATH
from shell_gate.usedby import UsedBy, UsedByError
from tests.helpers import HOME, eventually


def lookup(setup, cmd='sample.checked'):
    """Return the command and pack details the gate would hand to the validator."""
    found = find_command(setup.paths.commands, cmd, max_args_kb=64)
    assert found.status == 'ok', found.reason
    return found


def replace_validator(setup, body):
    """Replace the sample validator with another script, for tests that need it to misbehave."""
    path = setup.paths.commands / 'sample' / 'checked' / 'check.py'
    path.write_text(textwrap.dedent(body))
    setup.lock()


async def validate(setup, args, *, cmd='sample.checked', limit_s=5.0, budget_s=30.0, stderr_kb=4, environ=None):
    """Run the validator of a sample command and return its verdict."""
    found = lookup(setup, cmd)
    return await run_validator(found.command, found.meta, args, limit_s=limit_s, budget_s=budget_s,
                               stderr_kb=stderr_kb, environ=environ if environ is not None else {})


async def test_a_validator_accepts(setup):
    """Verify that exit code 0 accepts the arguments."""
    verdict = await validate(setup, {'name': 'web'})
    assert verdict.accepted, verdict.reason


async def test_a_validator_denies_with_its_stderr_as_the_reason(setup):
    """Verify that a non-zero exit denies, with what the validator printed to stderr as the reason."""
    verdict = await validate(setup, {'name': 'db-primary'})
    assert not verdict.accepted, 'a protected name must be denied'
    assert verdict.reason == "name 'db-primary' is protected", verdict.reason


async def test_validator_env_passes_only_the_named_variables(setup):
    """Verify that a variable the pack names reaches its validator with its value at the time of the call."""
    verdict = await validate(setup, {'name': 'web'}, environ={'SAMPLE_PROTECTED': 'web,api', 'OTHER': 'x'})
    assert not verdict.accepted and verdict.reason == "name 'web' is protected", verdict.reason


async def test_the_validator_gets_only_its_clean_environment(setup):
    """Verify that a validator sees HOME, the fixed PATH, PYTHONPATH, LAYER_COMMAND and its named variables only."""
    replace_validator(setup, """
        import json, os, sys
        print(json.dumps(dict(os.environ)), file=sys.stderr)
        sys.exit(1)
    """)
    environ = {'SAMPLE_PROTECTED': 'x', 'SECRET_TOKEN': 'nope', 'PYTHONHOME': '/nowhere', 'PYTHONWARNINGS': 'error',
               'LANG': 'de_DE.UTF-8'}
    seen = json.loads((await validate(setup, {'name': 'web'}, environ=environ)).reason)
    for added_by_python in ('LC_CTYPE', '__CF_USER_TEXT_ENCODING'):
        seen.pop(added_by_python, None)
    assert seen == {
        'HOME': str(HOME),
        'PATH': FIXED_PATH,
        'PYTHONPATH': str(setup.paths.commands / 'sample'),
        'LAYER_COMMAND': 'sample.checked',
        'SAMPLE_PROTECTED': 'x',
    }, seen


async def test_a_named_variable_the_server_lacks_is_not_set(setup):
    """Verify that a variable named in `validator_env` but missing from the server's environment is not set at all."""
    replace_validator(setup, """
        import os, sys
        print('SAMPLE_PROTECTED' in os.environ, file=sys.stderr)
        sys.exit(1)
    """)
    assert (await validate(setup, {'name': 'web'})).reason == 'False', 'a missing variable must stay missing'


async def test_the_arguments_arrive_as_json_on_stdin(setup):
    """Verify that the validator reads the arguments as JSON on standard input, text beyond ASCII included."""
    replace_validator(setup, """
        import sys
        print(sys.stdin.read(), file=sys.stderr)
        sys.exit(1)
    """)
    reason = (await validate(setup, {'name': 'مرحبا'})).reason
    assert json.loads(reason) == {'name': 'مرحبا'}, reason


async def test_a_silent_non_zero_exit_names_the_validator(setup):
    """Verify that a non-zero exit with nothing on stderr is denied with a reason that points at the validator."""
    replace_validator(setup, 'import sys\nsys.exit(3)\n')
    verdict = await validate(setup, {'name': 'web'})
    assert (verdict.accepted, verdict.reason) == (False, 'validator exited 3 without giving a reason'), verdict


async def test_a_crash_denies_with_the_traceback(setup):
    """Verify that a validator that crashes denies the request, with its traceback as the reason."""
    replace_validator(setup, 'raise RuntimeError("boom")\n')
    verdict = await validate(setup, {'name': 'web'})
    assert not verdict.accepted and 'Traceback' in verdict.reason and 'RuntimeError: boom' in verdict.reason, verdict


async def test_long_stderr_keeps_its_last_4_kb_with_a_marker(setup):
    """Verify that stderr over 4 KB keeps its last 4 KB, starting with a marker giving how many bytes came before."""
    replace_validator(setup, """
        import sys
        print('x' * 10000 + 'END', file=sys.stderr)
        sys.exit(1)
    """)
    reason = (await validate(setup, {'name': 'web'})).reason
    marker, kept = reason.split('\n', 1)
    assert marker == '[cut: 5,908 bytes before]', marker
    assert kept.endswith('x' * 100 + 'END') and len(kept) == 4095, len(kept)


async def test_validator_stderr_kb_changes_the_limit(setup):
    """Verify that `validator_stderr_kb` sets how much of stderr is kept."""
    replace_validator(setup, """
        import sys
        print('y' * 3000, file=sys.stderr)
        sys.exit(1)
    """)
    reason = (await validate(setup, {'name': 'web'}, stderr_kb=1)).reason
    assert reason.startswith('[cut: 1,977 bytes before]\n'), reason[:40]
    assert (await validate(setup, {'name': 'web'}, stderr_kb=8)).reason == 'y' * 3000, 'all of it fits in 8 KB'


def ended(pid):
    """Return whether a process has ended: gone, or a zombie its new parent has not reaped yet."""
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


async def test_a_validator_past_its_limit_is_stopped(setup, tmp_path):
    """Verify that a validator running past its time limit is killed with its children, and the request denied."""
    pids = tmp_path / 'pids'
    replace_validator(setup, f"""
        import os, subprocess, time
        child = subprocess.Popen(['sleep', '30'])
        open({str(pids)!r}, 'w').write(f'{{os.getpid()}} {{child.pid}}')
        time.sleep(30)
    """)
    started = time.monotonic()
    verdict = await validate(setup, {'name': 'web'}, limit_s=1.0)
    assert time.monotonic() - started < 5, 'the validator must be stopped at its limit'
    assert (verdict.accepted, verdict.reason) == (False, 'validator timed out after 1 s'), verdict
    await eventually(lambda: all(ended(pid) for pid in map(int, pids.read_text().split())), 5)


async def test_a_validator_past_the_budget_is_stopped(setup):
    """Verify that a validator still running when `run_command`'s budget runs out is stopped, and the request denied."""
    replace_validator(setup, 'import time\ntime.sleep(30)\n')
    verdict = await validate(setup, {'name': 'web'}, limit_s=5.0, budget_s=1.0)
    assert verdict.reason == "validator did not finish within run_command's 30-second budget", verdict.reason


async def test_a_validator_that_ends_in_time_is_accepted(setup):
    """Verify that a validator taking 2 seconds, within its limit, is accepted."""
    replace_validator(setup, 'import time\ntime.sleep(2)\n')
    assert (await validate(setup, {'name': 'web'}, limit_s=30.0)).accepted, 'a slow but timely validator accepts'


async def test_a_validated_call_leaves_the_pack_unchanged(setup):
    """Verify that after a validator imports a helper, no `__pycache__/` exists and the hash still matches."""
    before = pack_hash(setup.paths.commands / 'sample')
    assert (await validate(setup, {'name': 'web'})).accepted, 'the validator imports its helper and accepts'
    assert not list(setup.paths.commands.rglob('__pycache__')), 'python -B must write no compiled file'
    assert pack_hash(setup.paths.commands / 'sample') == before, 'the pack hash must not change'


async def test_an_unlisted_command_using_a_helper_is_denied(setup):
    """Verify that a validator whose command is missing from a helper's usage list fails with the guard's message."""
    (setup.paths.commands / 'sample' / '_helpers' / 'names.yaml').write_text('- sample.echo\n')
    setup.lock()
    verdict = await validate(setup, {'name': 'web'})
    assert not verdict.accepted, 'the guard must deny the request'
    assert ("command 'sample.checked' uses sample/_helpers/names.py but is not listed in sample/_helpers/names.yaml"
            in verdict.reason), verdict.reason


def make_helper(tmp_path, listed):
    """Write a helper and its usage list, and return the helper's path."""
    helpers = tmp_path / 'lxd' / '_helpers'
    helpers.mkdir(parents=True)
    (helpers / 'instances.yaml').write_text(json.dumps(listed))
    path = helpers / 'instances.py'
    path.write_text('USED_BY = UsedBy(__file__)\n')
    return path


def test_the_guard_passes_a_listed_command(tmp_path, monkeypatch):
    """Verify that a command listed in the helper's YAML file passes the guard."""
    monkeypatch.setenv('LAYER_COMMAND', 'lxd.apt-upgrade')
    guard = UsedBy(str(make_helper(tmp_path, ['lxd.restart-instance', 'lxd.apt-upgrade'])))
    assert 'lxd.apt-upgrade' in guard.commands, guard.commands


def test_the_guard_refuses_an_unlisted_command(tmp_path, monkeypatch):
    """Verify that a command missing from the list raises, naming the command, the helper and the list."""
    monkeypatch.setenv('LAYER_COMMAND', 'lxd.apt-upgrade')
    with pytest.raises(UsedByError) as caught:
        UsedBy(str(make_helper(tmp_path, ['lxd.restart-instance'])))
    assert str(caught.value) == (
        "command 'lxd.apt-upgrade' uses lxd/_helpers/instances.py but is not listed in lxd/_helpers/instances.yaml")


def test_the_guard_refuses_without_layer_command(tmp_path, monkeypatch):
    """Verify that a missing `LAYER_COMMAND` raises rather than assuming anything."""
    monkeypatch.delenv('LAYER_COMMAND', raising=False)
    with pytest.raises(UsedByError) as caught:
        UsedBy(str(make_helper(tmp_path, ['lxd.apt-upgrade'])))
    assert 'LAYER_COMMAND is not set' in str(caught.value), str(caught.value)


def test_the_guard_refuses_a_missing_list(tmp_path, monkeypatch):
    """Verify that a helper whose usage list is missing raises."""
    monkeypatch.setenv('LAYER_COMMAND', 'lxd.apt-upgrade')
    path = make_helper(tmp_path, ['lxd.apt-upgrade'])
    path.with_suffix('.yaml').unlink()
    with pytest.raises(UsedByError) as caught:
        UsedBy(str(path))
    assert 'lxd/_helpers/instances.yaml' in str(caught.value), str(caught.value)


async def test_a_validator_that_cannot_start_denies(setup, monkeypatch):
    """Verify that a validator the system cannot start denies the request, with the system's reason."""
    async def refuse(*_argv, **_kwargs):
        raise OSError(24, 'Too many open files')

    monkeypatch.setattr('shell_gate.packs.validators.asyncio.create_subprocess_exec', refuse)
    verdict = await validate(setup, {'name': 'web'})
    assert not verdict.accepted, 'a validator that never ran must not accept'
    assert verdict.reason == 'validator could not start: [Errno 24] Too many open files', verdict.reason


async def test_a_validator_that_ignores_its_stdin_decides_by_its_exit_code(setup):
    """Verify that a validator that closes stdin before reading it is judged by its exit code, not the broken pipe."""
    replace_validator(setup, 'import os\nos.close(0)\n')
    verdict = await validate(setup, {'name': 'x' * 400_000})
    assert verdict.accepted, verdict.reason
