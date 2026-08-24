import io
import sys

import pytest

from engine_agent.platform.console import harden_console_streams


def _gbk_stdout() -> io.TextIOWrapper:
    return io.TextIOWrapper(io.BytesIO(), encoding="gbk", errors="strict")


def test_gbk_stream_raises_without_hardening(monkeypatch: pytest.MonkeyPatch):
    stream = _gbk_stdout()
    monkeypatch.setattr(sys, "stdout", stream)

    with pytest.raises(UnicodeEncodeError):
        print("[CFD] ✓ NUMECA网格已验证 • ⚠️")
        stream.flush()


def test_hardened_gbk_stream_replaces_instead_of_raising(
    monkeypatch: pytest.MonkeyPatch,
):
    stream = _gbk_stdout()
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(sys, "stderr", _gbk_stdout())

    harden_console_streams()
    print("[CFD] ✓ NUMECA网格已验证 • ⚠️ ❌")
    stream.flush()

    written = stream.buffer.getvalue().decode("gbk")
    assert "NUMECA网格已验证" in written
    assert "?" in written  # 不可编码字符被替换而不是抛异常


def test_streams_without_reconfigure_are_left_alone(
    monkeypatch: pytest.MonkeyPatch,
):
    class BareStream:
        def write(self, text: str) -> int:
            return len(text)

    monkeypatch.setattr(sys, "stdout", BareStream())
    monkeypatch.setattr(sys, "stderr", None)

    harden_console_streams()  # 不抛异常即通过
