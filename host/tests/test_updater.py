"""updater.py: what is taken from PyPI and how pip is run."""
import io
import json

import pytest

from telecue_host import updater


def pypi(monkeypatch, version, requires):
    body = json.dumps({"info": {"version": version, "requires_dist": requires}}).encode()
    monkeypatch.setattr(updater.urllib.request, "urlopen", lambda req, timeout: io.BytesIO(body))


def test_latest_reads_version_and_ejs_pin(monkeypatch):
    pypi(monkeypatch, "2026.12.12", ['yt-dlp-ejs==0.9.0; extra == "default"', "requests>=2"])
    assert updater._latest() == ("2026.12.12", "yt-dlp-ejs==0.9.0")


@pytest.mark.parametrize("spec", [
    'yt-dlp-ejs@https://evil.example/x.whl; extra == "default"',
    'yt-dlp-ejs[extra]==1; extra == "default"',
    "yt-dlp-ejs==0.9.0 --index-url=https://evil.example",
])
def test_odd_ejs_requirement_is_ignored(monkeypatch, spec):
    pypi(monkeypatch, "2026.12.12", [spec])
    assert updater._latest() == ("2026.12.12", None)


@pytest.mark.parametrize("version", ["", "latest", "2026.12.12 --pre", "1.0", None, "2026.12.12@x"])
def test_odd_version_is_refused(monkeypatch, version):
    pypi(monkeypatch, version, [])
    with pytest.raises(ValueError):
        updater._latest()


def test_pip_runs_isolated_and_wheels_only(monkeypatch):
    seen = {}

    class Done:
        returncode, stdout = 0, b""

    def run(args, **kw):
        seen["args"] = args
        return Done()

    monkeypatch.setattr(updater.subprocess, "run", run)
    updater._pip_install("target", ["yt-dlp==2026.12.12"])
    args = seen["args"]
    assert args[1:4] == ["-I", "-m", "pip"]
    assert "--isolated" in args and "--only-binary=:all:" in args and "--no-deps" in args
    assert args[-1] == "yt-dlp==2026.12.12"
