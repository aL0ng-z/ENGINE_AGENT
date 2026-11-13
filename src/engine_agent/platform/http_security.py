"""本机 HTTP 服务的 Host 与浏览器写请求来源边界。"""

from urllib.parse import urlsplit
from flask import abort, request


def install_http_security(app, *, host=None, allowed_origins=()):
    trusted = {"localhost", "127.0.0.1", "[::1]"}
    if host and host not in {"0.0.0.0", "::"}:
        trusted.add(str(host))
    if app.config.get("TRUSTED_HOSTS") is None:
        app.config["TRUSTED_HOSTS"] = sorted(trusted)
    origins = {str(value).rstrip("/") for value in allowed_origins if value}

    @app.before_request
    def check_browser_origin():
        if request.method in {"GET", "HEAD", "OPTIONS"}:
            return
        origin = request.headers.get("Origin")
        if origin:
            origin = origin.rstrip("/")
            parsed = urlsplit(origin)
            if parsed.scheme not in {"http", "https"} or (
                origin != request.host_url.rstrip("/") and origin not in origins
            ):
                abort(403)
        elif request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}:
            abort(403)
