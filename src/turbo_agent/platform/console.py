"""Defensive console-stream hardening for chains that print rich Unicode."""

from __future__ import annotations

import sys


def harden_console_streams() -> None:
    """Stop ``print`` from raising on characters the console encoding lacks.

    进度输出大量使用 ``✓/⚠️/❌/•`` 等字符；当 stdout/stderr 被重定向到管道或
    文件时（Windows 默认 GBK），一次 ``print`` 的 ``UnicodeEncodeError`` 会被
    各阶段的 ``except Exception`` 捕获并把整条链误判为 status=error。这里只把
    错误处理器改为 ``replace``（编码本身保持不变），无法编码的字符降级为
    ``?`` 而不再抛异常。对不支持 ``reconfigure`` 的流对象（如测试替身、
    ``pythonw`` 的 ``None``）保持原样。
    """

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(errors="replace")
        except (OSError, ValueError, TypeError):
            continue


__all__ = ["harden_console_streams"]
