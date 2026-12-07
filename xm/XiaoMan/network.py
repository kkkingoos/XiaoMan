"""Fetch/XHR 响应读取与等待。"""
import fnmatch
import json
import time
from .errors import Error, TimeoutError


def headers(values):
    return [(name, bytes.fromhex(value).decode("latin-1")) for name, value in values]


class Response:
    def __init__(self, page, record, *, navigation=False):
        self._page = page
        self._record = record
        self._navigation = navigation

    @property
    def url(self):
        return self._head["url"]

    @property
    def status(self):
        return self._head["status"]

    @property
    def ok(self):
        return 200 <= self.status < 300

    @property
    def _head(self):
        return self._record if self._navigation else self._record["response"]

    @property
    def headers(self):
        return dict(headers(self._head["headers"]))

    @property
    def header_values(self):
        return headers(self._head["headers"])

    @property
    def request_method(self):
        return "GET" if self._navigation else self._record["method"]

    def body(self, *, timeout=None):
        if self._navigation:
            raise Error("Navigation response body is not exposed by the existing host API; use page.content() for DOM")
        budget = self._page._timeout(timeout)
        deadline = time.monotonic() + budget / 1000
        while True:
            record = self._page._call("response.get", self._record["document"], self._record["id"], timeout=max(1, (deadline - time.monotonic()) * 1000))
            self._record = record
            if record["error"] is not None:
                raise Error(record["error"])
            if record["finished"]:
                if record["truncated"]:
                    raise Error("Captured response body was truncated")
                return bytes.fromhex(record["body_hex"])
            if time.monotonic() >= deadline:
                raise TimeoutError("Response body did not finish")
            time.sleep(.001)

    def text(self, *, encoding="utf-8", timeout=None):
        return self.body(timeout=timeout).decode(encoding)

    def json(self, *, timeout=None):
        return json.loads(self.text(timeout=timeout))


class ResponseWaiter:
    def __init__(self, page, predicate, timeout=None):
        self.page = page
        self.predicate = predicate
        self.timeout = page._timeout(timeout)
        self.baseline = set()
        self.value = None

    def __enter__(self):
        self.baseline = {(row["document"], row["id"]) for row in self.page._call("page.responses")}
        self.deadline = time.monotonic() + self.timeout / 1000
        return self

    def __exit__(self, kind, *_):
        if kind is not None:
            return False
        self.value = self.wait()

    def wait(self):
        deadline = getattr(self, "deadline", time.monotonic() + self.timeout / 1000)
        while True:
            remaining = max(1, (deadline - time.monotonic()) * 1000)
            for row in self.page._call("page.responses", timeout=remaining):
                if row["response"] is None or (row["document"], row["id"]) in self.baseline:
                    continue
                response = Response(self.page, row)
                matches = self.predicate(response) if callable(self.predicate) else fnmatch.fnmatchcase(response.url, self.predicate)
                if matches:
                    return response
            if time.monotonic() >= deadline:
                raise TimeoutError("No matching Fetch/XHR response")
            time.sleep(.001)
