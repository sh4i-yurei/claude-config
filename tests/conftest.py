"""Keep every test away from the real home folder, Claude's folder and the vault.

pytest imports this file before any test module, so the research tools' paths
computed from Path.home() at import time land inside a temporary session folder.

Also keep a mutant that mutmut stops for running too long from leaving a core dump.

mutmut stops such a mutant with SIGXCPU, whose default action dumps core. A soft
RLIMIT_CORE of exactly 1 byte makes the kernel skip the dump, including a dump
piped to systemd-coredump, and the process still dies by SIGXCPU, so mutmut's
verdict stays "timeout". mutmut runs pytest once per mutant inside a process it
forked, after setting MUTANT_UNDER_TEST, so ordinary test runs are untouched.
"""

import atexit
import os
import resource
import shutil
import site
import tempfile

import pytest

FOLDERS = (
    ("HOME", "home"),
    ("SECOND_BRAIN", "vault"),
    ("CLAUDE_CONFIG_DIR", "claude"),
)

# The Python programs the tests start keep the user site's packages, such as
# mutmut, even though HOME no longer points at the real home folder.
os.environ.setdefault("PYTHONUSERBASE", site.getuserbase())

# A builder seat runs these tests too, and the guard judges a command by the seat's
# name, so each test sets the name it needs.
os.environ.pop("OPENRIG_SESSION_NAME", None)

SESSION_FOLDER = tempfile.mkdtemp(prefix="claude-config-tests-")
atexit.register(shutil.rmtree, SESSION_FOLDER, True)
for name, subfolder in FOLDERS:
    path = os.path.join(SESSION_FOLDER, subfolder)
    os.mkdir(path)
    os.environ[name] = path


def pytest_configure(config):
    if not os.environ.get("MUTANT_UNDER_TEST"):
        return
    _soft, hard = resource.getrlimit(resource.RLIMIT_CORE)
    if hard != 0:
        resource.setrlimit(resource.RLIMIT_CORE, (1, hard))


@pytest.fixture(autouse=True)
def isolated_home(tmp_path_factory, monkeypatch):
    """Give each test its own home, vault and Claude folders."""
    folder = tmp_path_factory.mktemp("isolated")
    for name, subfolder in FOLDERS:
        path = folder / subfolder
        path.mkdir()
        monkeypatch.setenv(name, str(path))
