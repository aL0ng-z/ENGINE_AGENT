"""WSGI 兼容入口：保留 ``app`` 全局对象与 ``create_app`` re-export。

工厂实现位于 ``engine_agent.web.factory``；新部署应从 factory 导入
``create_app``，CLI 路径不再 import 本模块以免产生多余的全局 app 副作用。
"""

import atexit
from threading import Lock

from werkzeug.local import LocalProxy

from .factory import create_app

_application = None
_application_lock = Lock()


def _get_application():
    from engine_agent.composition.container import create_application_container

    global _application
    with _application_lock:
        if _application is None:
            container = create_application_container(recover_runtime=True)
            try:
                _application = create_app(container=container)
            except BaseException:
                container.close()
                raise
            atexit.register(container.close)
        return _application


app = LocalProxy(_get_application)


__all__ = ["app", "create_app"]
