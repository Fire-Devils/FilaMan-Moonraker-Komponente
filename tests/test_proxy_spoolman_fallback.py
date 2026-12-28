"""Spoolman fallback replies of the proxy, run without a Moonraker install."""

import asyncio
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path

PATHS = ("/v1/info", "/v1/health", "/v1/vendor")

INFO = {
    "version": "1.0.0",
    "debug_mode": False,
    "automatic_backups": False,
    "data_dir": "",
    "logs_dir": "",
    "backups_dir": "",
    "db_type": "sqlite",
    "git_commit": None,
    "build_date": None,
}
EXPECTED = {"/v1/info": INFO, "/v1/health": {"status": "healthy"}, "/v1/vendor": []}


def _load_filaman() -> types.ModuleType:
    # filaman.py is a Moonraker component and only needs "..common" at import time
    for name in ("mr_stub", "mr_stub.components"):
        package = types.ModuleType(name)
        package.__path__ = []
        sys.modules[name] = package
    common = types.ModuleType("mr_stub.common")
    common.HistoryFieldData = common.RequestType = object
    sys.modules["mr_stub.common"] = common

    source = Path(__file__).resolve().parents[1] / "filaman.py"
    spec = importlib.util.spec_from_file_location("mr_stub.components.filaman", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


filaman = _load_filaman()


class ServerError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


class Response:
    def __init__(self, status_code, data=None):
        self.status_code = status_code
        self.content = json.dumps(data).encode()
        self.error = None if status_code < 400 else "Error"
        self.headers = {}

    def has_error(self):
        return self.status_code >= 400

    def json(self):
        return json.loads(self.content)

    def raise_for_status(self):
        if self.has_error():
            raise ServerError(f"HTTP error: {self.status_code}", self.status_code)


class WebRequest:
    def __init__(self, **args):
        self.args = args

    def get(self, key, default=None):
        return self.args.get(key, default)

    get_str = get_boolean = get


class ProxyFallbackTest(unittest.TestCase):
    def proxy(self, path, responses, method="GET", v2=True):
        """Run one proxy request; responses are (plugin, native)."""
        manager = filaman.FilaManManager.__new__(filaman.FilaManManager)
        manager.server = types.SimpleNamespace(error=ServerError)
        manager.server_url = "http://filaman"
        manager.api_url = "http://filaman/api/v1"
        pending = list(responses)

        async def request(method, url, body=None):
            return pending.pop(0)

        manager._request = request
        web_request = WebRequest(
            request_method=method, path=path, use_v2_response=v2
        )
        return asyncio.run(manager._proxy_filaman_request(web_request))

    def missing(self):
        return Response(404), Response(404)

    def test_fallback_v2(self):
        for path in PATHS:
            with self.subTest(path=path):
                self.assertEqual(
                    self.proxy(path, self.missing()),
                    {"response": EXPECTED[path], "response_headers": {}, "error": None},
                )

    def test_fallback_plain(self):
        for path in PATHS:
            with self.subTest(path=path):
                self.assertEqual(
                    self.proxy(path, self.missing(), v2=False), EXPECTED[path]
                )

    def test_replies_are_fresh_objects(self):
        for path in PATHS:
            with self.subTest(path=path):
                first = self.proxy(path, self.missing(), v2=False)
                first.clear()
                if isinstance(first, list):
                    first.append("changed")
                else:
                    first["changed"] = True
                self.assertEqual(
                    self.proxy(path, self.missing(), v2=False), EXPECTED[path]
                )

    def test_plugin_reply_wins(self):
        for path in PATHS:
            with self.subTest(path=path):
                reply = self.proxy(path, [Response(200, {"from": "plugin"})])
                self.assertEqual(reply["response"], {"from": "plugin"})

    def test_other_errors_stay_visible(self):
        for status in (401, 403, 500):
            for path in PATHS:
                with self.subTest(path=path, status=status):
                    reply = self.proxy(path, [Response(status)])
                    self.assertEqual(reply["error"]["status_code"], status)
                    with self.assertRaises(ServerError):
                        self.proxy(path, [Response(status)], v2=False)

    def test_other_requests_stay_404(self):
        for method, path in (("GET", "/v1/vendor/5"), ("POST", "/v1/vendor")):
            with self.subTest(method=method, path=path):
                reply = self.proxy(path, self.missing(), method=method)
                self.assertEqual(reply["error"]["status_code"], 404)
                with self.assertRaises(ServerError):
                    self.proxy(path, self.missing(), method=method, v2=False)


if __name__ == "__main__":
    unittest.main()
