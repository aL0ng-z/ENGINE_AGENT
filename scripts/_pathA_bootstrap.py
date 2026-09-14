"""临时 bootstrap：绕过 aiohttp import 期的 Windows 证书库加载。

aiohttp 在 import 时调 ``ssl.create_default_context()``，其 Windows 分支
``_load_windows_store_certs`` 在当前证书库状态下抛 ``ASN1: NOT_ENOUGH_DATA``。
实际 LLM 调用走 httpx，不走 aiohttp 的 vendor transport；这里仅让 aiohttp
能 import 完成，不改变其他 TLS 行为。
"""

import ssl


def _no_windows_store(self, storename, purpose):
    return None


if hasattr(ssl.SSLContext, "_load_windows_store_certs"):
    ssl.SSLContext._load_windows_store_certs = _no_windows_store

import os  # noqa: E402
import runpy  # noqa: E402
import sys  # noqa: E402

sys.path.insert(0, r"D:\ENGINE_AGENT\scripts")
os.chdir(r"D:\ENGINE_AGENT")
runpy.run_path(r"D:\ENGINE_AGENT\scripts\pathA_langgraph_test.py", run_name="__main__")
