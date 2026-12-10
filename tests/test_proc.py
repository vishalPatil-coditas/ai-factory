"""proc.run_with_timeout / kill_tree: a Ctrl-C or SIGTERM during a child must not leave the child running."""

import subprocess

import pytest

from factory import proc


class FakeProc:
    pid = 4242

    def __init__(self, error: BaseException | None = None):
        self.error, self.waited = error, False

    def communicate(self, timeout=None):
        if self.error is not None:
            raise self.error
        return "out", None

    def wait(self, timeout=None):
        self.waited = True
        return 0

    returncode = 0


@pytest.mark.parametrize("error", [KeyboardInterrupt(), SystemExit(2), RuntimeError("boom")])
def test_run_with_timeout_kills_the_tree_when_interrupted(monkeypatch, error):
    fake = FakeProc(error)
    killed = []
    monkeypatch.setattr(proc.subprocess, "Popen", lambda *a, **kw: fake)
    monkeypatch.setattr(proc, "kill_tree", lambda p: killed.append(p))
    with pytest.raises(type(error)):
        proc.run_with_timeout(["x"], {}, timeout=5)
    assert killed == [fake]


def test_run_with_timeout_still_returns_normally(monkeypatch):
    fake = FakeProc()
    killed = []
    monkeypatch.setattr(proc.subprocess, "Popen", lambda *a, **kw: fake)
    monkeypatch.setattr(proc, "kill_tree", lambda p: killed.append(p))
    out = proc.run_with_timeout(["x"], {}, timeout=5)
    assert (out.returncode, out.output, out.timed_out) == (0, "out", False) and killed == []


def test_run_with_timeout_timeout_path_is_unchanged(monkeypatch):
    class Slow(FakeProc):
        calls = 0

        def communicate(self, timeout=None):
            Slow.calls += 1
            if Slow.calls == 1:
                raise subprocess.TimeoutExpired("x", timeout)
            return "partial", None

    fake, killed = Slow(), []
    monkeypatch.setattr(proc.subprocess, "Popen", lambda *a, **kw: fake)
    monkeypatch.setattr(proc, "kill_tree", lambda p: killed.append(p))
    out = proc.run_with_timeout(["x"], {}, timeout=1)
    assert out.timed_out and out.returncode is None and out.output == "partial" and killed == [fake]
