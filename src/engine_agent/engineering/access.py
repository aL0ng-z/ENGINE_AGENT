"""本次 MCP 请求的宿主权限。"""

from contextlib import contextmanager
from contextvars import ContextVar

_host_request = ContextVar("engineering_host_request", default=False)


@contextmanager
def host_request(authorized):
    token = _host_request.set(authorized)
    try:
        yield
    finally:
        _host_request.reset(token)


def require_host():
    if not _host_request.get():
        raise PermissionError("此操作需要宿主凭据")
