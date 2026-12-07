"""页面操作、元素定位和鼠标输入。"""
import json
import math
import time
from .errors import ClosedError, Error, TimeoutError
from .network import Response, ResponseWaiter


def js(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False)


class Page:
    def __init__(self, context, page_id, settings):
        self.context = context
        self._id = page_id
        self.settings = settings
        self.closed = False
        self.close_report = None
        self.mouse = Mouse(self)
        self._default_timeout = settings["execution_timeout_seconds"] * 1000

    def _timeout(self, timeout):
        value = self._default_timeout if timeout is None else timeout
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError("timeout must be finite positive milliseconds")
        return value

    def set_default_timeout(self, timeout):
        self._default_timeout = self._timeout(timeout)

    def _call(self, operation, *args, timeout=None):
        if self.closed or self.context.closed:
            raise ClosedError("Page is closed")
        return self.context.browser._process.call(operation, self._id, *args, timeout=self._timeout(timeout))

    def _state(self):
        return self._call("page.state")

    @property
    def url(self):
        return self._state()["url"]

    @property
    def page_errors(self):
        return self._call("page.errors")

    def goto(self, url, *, wait_until="load", timeout=None):
        budget = self._timeout(timeout)
        start = time.monotonic()
        self._call("page.goto", url, timeout=budget)
        self.wait_for_load_state(wait_until, timeout=max(1, budget - (time.monotonic() - start) * 1000))
        head = self._state()["response"]
        return Response(self, head, navigation=True) if head is not None else None

    def reload(self, *, wait_until="load", timeout=None):
        budget = self._timeout(timeout)
        start = time.monotonic()
        self._call("page.reload", timeout=budget)
        self.wait_for_load_state(wait_until, timeout=max(1, budget - (time.monotonic() - start) * 1000))
        head = self._state()["response"]
        return Response(self, head, navigation=True) if head is not None else None

    def evaluate(self, expression, arg=None, *, timeout=None):
        source = """(() => {
            let value = (0,eval)(%s);
            if (typeof value === 'function') value = value(%s);
            if (value !== null && (typeof value === 'object' || typeof value === 'function') && typeof value.then === 'function')
                throw new TypeError('XiaoMan evaluate currently requires a synchronous result; use wait_for_function');
            if (typeof value === 'function' || typeof value === 'symbol')
                throw new TypeError('XiaoMan evaluate requires a JSON result');
            return JSON.stringify({defined:value !== undefined,value:value});
        })()""" % (js(expression), js(arg))
        encoded = self._call("page.evaluate", source, timeout=timeout)
        result = json.loads(encoded)
        return result["value"] if result["defined"] else None

    def content(self):
        return self.evaluate("document.documentElement === null ? '' : document.documentElement.outerHTML")

    def title(self):
        return self.evaluate("document.title")

    def wait_for_load_state(self, state="load", *, timeout=None):
        if state not in ("load", "domcontentloaded", "commit"):
            raise ValueError("Supported load states: commit, domcontentloaded, load")
        deadline = time.monotonic() + self._timeout(timeout) / 1000
        while True:
            current = self._call("page.state", timeout=max(1, (deadline - time.monotonic()) * 1000))
            if (state == "load" and current["loaded"]) or (state == "domcontentloaded" and current["domcontentloaded"]) or (state == "commit" and current["response"] is not None):
                return
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Page did not reach {state}")
            time.sleep(.001)

    def wait_for_function(self, expression, arg=None, *, timeout=None, polling=10):
        if polling <= 0:
            raise ValueError("polling must be positive milliseconds")
        deadline = time.monotonic() + self._timeout(timeout) / 1000
        condition = "(argument) => {let value = (0,eval)(" + js(expression) + ");if(typeof value === 'function')value=value(argument);if(value && typeof value.then==='function')throw new TypeError('Wait condition must be synchronous');return Boolean(value)}"
        while True:
            if self.evaluate(condition, arg, timeout=max(1, (deadline - time.monotonic()) * 1000)):
                return
            if time.monotonic() >= deadline:
                raise TimeoutError("Page condition did not become true")
            time.sleep(min(polling / 1000, max(0, deadline - time.monotonic())))

    def wait_for_timeout(self, milliseconds):
        if not isinstance(milliseconds, (int, float)) or not math.isfinite(milliseconds) or milliseconds < 0:
            raise ValueError("wait must be finite nonnegative milliseconds")
        # 等待期间，页面任务与网络请求仍继续执行。
        time.sleep(milliseconds / 1000)

    def locator(self, selector):
        return Locator(self, selector)

    def click(self, selector, *, timeout=None):
        return self.locator(selector).click(timeout=timeout)

    def expect_response(self, predicate, *, timeout=None):
        return ResponseWaiter(self, predicate, timeout)

    def wait_for_response(self, predicate, *, timeout=None):
        with self.expect_response(predicate, timeout=timeout) as waiter:
            pass
        return waiter.value

    def close(self):
        if self.closed:
            return
        try:
            self.close_report = self._call("page.close")
        finally:
            self.closed = True
            self.context.pages.remove(self)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class Mouse:
    def __init__(self, page):
        self.page = page

    def move(self, x, y, *, timeout=None):
        self.page._call("mouse.move", x, y, timeout=timeout)

    def click(self, x, y, *, timeout=None):
        self.page._call("mouse.click", x, y, timeout=timeout)

    def down(self, *, button="left", timeout=None):
        self.page._call("mouse.down", button, timeout=timeout)

    def up(self, *, button="left", timeout=None):
        self.page._call("mouse.up", button, timeout=timeout)

    def wheel(self, delta_x, delta_y, *, timeout=None):
        self.page._call("mouse.wheel", delta_x, delta_y, timeout=timeout)


class Locator:
    def __init__(self, page, selector, index=None):
        self.page = page
        self.selector = selector
        self.index = index

    def nth(self, index):
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise ValueError("Locator index must be nonnegative")
        return Locator(self.page, self.selector, index)

    @property
    def first(self):
        return self.nth(0)

    def _expression(self, body, *, missing="throw new Error('Element not found')"):
        target = f"nodes[{self.index}]" if self.index is not None else "nodes[0]"
        strict = "if(nodes.length>1)throw new Error('Locator matched multiple elements');" if self.index is None else ""
        return "(() => {const nodes=document.querySelectorAll(" + js(self.selector) + ");" + strict + "const el=" + target + ";if(!el){" + missing + "}" + body + "})()"

    def count(self):
        return self.page.evaluate("document.querySelectorAll(" + js(self.selector) + ").length")

    def text_content(self):
        return self.page.evaluate(self._expression("return el.textContent;"))

    def inner_text(self):
        return self.page.evaluate(self._expression("return el.innerText;"))

    def get_attribute(self, name):
        return self.page.evaluate(self._expression("return el.getAttribute(" + js(name) + ");"))

    def bounding_box(self):
        return self.page.evaluate(self._expression("const r=el.getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,height:r.height};", missing="return null;"))

    def is_visible(self):
        return self.page.evaluate(self._expression("const r=el.getBoundingClientRect();const s=getComputedStyle(el);return r.width>0&&r.height>0&&s.visibility!=='hidden'&&s.visibility!=='collapse';", missing="return false;"))

    def wait_for(self, *, state="visible", timeout=None):
        if state not in ("attached", "detached", "visible", "hidden"):
            raise ValueError("Unsupported locator wait state")
        visible = "const r=el.getBoundingClientRect();const s=getComputedStyle(el);const shown=r.width>0&&r.height>0&&s.visibility!=='hidden'&&s.visibility!=='collapse';"
        body = {"attached": "return true;", "detached": "return false;", "visible": visible + "return shown;", "hidden": visible + "return !shown;"}[state]
        absent = "return true;" if state in ("hidden", "detached") else "return false;"
        self.page.wait_for_function(self._expression(body, missing=absent), timeout=timeout)

    def click(self, *, timeout=None):
        budget = self.page._timeout(timeout)
        started = time.monotonic()
        self.wait_for(state="visible", timeout=budget)
        point = self.page.evaluate(self._expression("el.scrollIntoView({block:'center',inline:'center'});const r=el.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2];"), timeout=max(1, budget - (time.monotonic() - started) * 1000))
        self.page.mouse.click(*point, timeout=max(1, budget - (time.monotonic() - started) * 1000))
