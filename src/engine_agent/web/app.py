"""WSGI 兼容入口：保留 ``app`` 全局对象与 ``create_app`` re-export。

工厂实现位于 ``engine_agent.web.factory``。WSGI 仅支持同一运行目录的单个
worker，服务器关闭时应先调用应用的 WebServices.close()。
"""

from threading import Lock

from werkzeug.local import LocalProxy

from .factory import create_app

_application = None
_application_lock = Lock()


def _get_application():
    global _application
    with _application_lock:
        if _application is None:
            _application = create_app()
        return _application


app = LocalProxy(_get_application)


__all__ = ["app", "create_app"]
