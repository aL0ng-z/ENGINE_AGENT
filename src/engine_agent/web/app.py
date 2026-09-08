"""WSGI 兼容入口：保留 ``app`` 全局对象与 ``create_app`` re-export。

工厂实现位于 ``engine_agent.web.factory``；新部署应从 factory 导入
``create_app``，CLI 路径不再 import 本模块以免产生多余的全局 app 副作用。
"""

from .factory import create_app

# WSGI/import compatibility.  New deployments should call ``create_app``.
app = create_app(initialize=False)


__all__ = ["app", "create_app"]
