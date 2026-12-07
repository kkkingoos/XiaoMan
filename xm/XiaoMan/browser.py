"""浏览器与上下文管理。"""
from pathlib import Path
from ._config import Configuration, resolve_proxy, runtime_arguments
from ._process import Process
from ._runner import export_resources
from .errors import ClosedError, Error


def launch(*, config_dir=None, executable_path=None, output_root=None, proxy=...):
    configuration = Configuration.load(config_dir)
    if executable_path is not None:
        configuration.launch["executable"] = str(Path(executable_path).resolve())
    if output_root is not None:
        configuration.launch["output_root"] = str(Path(output_root).resolve())
    if proxy is not ...:
        configuration.settings["proxy"] = resolve_proxy(proxy)
    return Browser(configuration)


class Browser:
    def __init__(self, configuration):
        self.configuration = configuration
        self._process = Process(configuration)
        self.contexts = []
        self.closed = False

    @property
    def output_directory(self):
        return self._process.output

    def new_context(self, **settings):
        if self.closed:
            raise ClosedError("Browser is closed")
        resolved = self.configuration.resolve(settings)
        context_id = self._process.call("context.new", *runtime_arguments(resolved, self.output_directory))
        context = BrowserContext(self, context_id, resolved)
        self.contexts.append(context)
        return context

    def close(self):
        if self.closed:
            return
        failures = []
        try:
            for context in list(self.contexts):
                try:
                    context.close()
                except Exception as error:
                    failures.append(str(error))
        finally:
            self.closed = True
            try:
                self._process.close()
            except Exception as error:
                failures.append(str(error))
        if failures:
            raise Error("; ".join(failures))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class BrowserContext:
    def __init__(self, browser, context_id, settings):
        self.browser = browser
        self._id = context_id
        self.settings = settings
        self.pages = []
        self.closed = False
        self.close_report = None

    def _call(self, operation, *args):
        if self.closed:
            raise ClosedError("Context is closed")
        return self.browser._process.call(operation, self._id, *args,
                                          timeout=self.settings["execution_timeout_seconds"] * 1000)

    def new_page(self, **settings):
        from .page import Page
        resolved = dict(self.settings)
        allowed = {"execution_timeout_seconds", "width", "height", "device_pixel_ratio",
                   "outer_width_ratio", "outer_height_ratio", "screen_x", "screen_y",
                   "color_gamut", "native_input", "scrollbar_width", "scrollbar_height"}
        unknown = set(settings) - allowed
        if unknown:
            raise ValueError(f"Unknown page settings: {unknown}")
        resolved.update(settings)
        from ._config import resolve_settings
        resolved = resolve_settings(resolved)
        page_id = self._call("page.new", *runtime_arguments(resolved, self.browser.output_directory))
        page = Page(self, page_id, resolved)
        self.pages.append(page)
        return page

    def add_init_script(self, script):
        """注册后续顶层文档的初始化脚本；不改写已运行的文档。"""
        self._call("context.add_init_script", script)

    def cookies(self):
        rows = self._call("context.cookies")
        for row in rows:
            row["name"] = bytes.fromhex(row.pop("name_hex")).decode("latin-1")
            row["value"] = bytes.fromhex(row.pop("value_hex")).decode("latin-1")
        return rows

    def set_cookie(self, url, raw):
        self._call("context.set_cookie", url, raw)

    def add_cookies(self, cookies):
        """根据显式 URL 和字段设置 Cookie。"""
        for cookie in cookies:
            raw = cookie["name"] + "=" + cookie["value"]
            for name in ("domain", "path"):
                if name in cookie:
                    raw += "; " + name + "=" + cookie[name]
            for name, attribute in (("secure", "Secure"), ("httpOnly", "HttpOnly")):
                if cookie.get(name):
                    raw += "; " + attribute
            if "sameSite" in cookie:
                raw += "; SameSite=" + cookie["sameSite"]
            if "expires" in cookie and cookie["expires"] != -1:
                from email.utils import formatdate
                raw += "; Expires=" + formatdate(cookie["expires"], usegmt=True)
            self.set_cookie(cookie["url"], raw)

    def clear_cookies(self):
        self._call("context.clear_cookies")

    def close(self):
        if self.closed:
            return
        failures = []
        try:
            for page in list(self.pages):
                try:
                    page.close()
                except Exception as error:
                    failures.append(str(error))
        finally:
            try:
                self.close_report = self._call("context.close")
            except Exception as error:
                failures.append(str(error))
            finally:
                self.closed = True
                self.browser.contexts.remove(self)
        directory = self.browser.output_directory
        trace = directory / "trace" / str(self._id)
        if self.close_report is not None and trace.is_dir():
            self.close_report["resources"] = export_resources(directory, trace_directory=trace,
                                                              resource_directory=directory / "resources" / str(self._id))
        if failures:
            raise Error("; ".join(failures))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
