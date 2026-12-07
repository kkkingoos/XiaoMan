"""管理 XiaoMan 会话的启动、通信与关闭。"""
from contextlib import ExitStack
import json
import queue
import subprocess
import threading

from ._runtime import environment, executable
from .errors import ClosedError, Error, TimeoutError


class Process:
    def __init__(self, configuration):
        self._stack = ExitStack()
        self._closed = False
        self._next = 0
        self._lock = threading.RLock()
        self._messages = queue.Queue()
        self._default_timeout = configuration.settings["execution_timeout_seconds"] * 1000
        program = executable(configuration)
        self.output = configuration.create_output()
        self.native = None
        self._reader = None
        try:
            env = environment(self.output)
            log = self._stack.enter_context((self.output / "session.log").open("wb"))
            self.native = subprocess.Popen([str(program), "--session"], cwd=program.parent, env=env,
                                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                                           text=True, encoding="utf-8", errors="strict", bufsize=1)
            self._reader = threading.Thread(target=self._read, name="xiaoman-response-reader")
            self._reader.start()
            if self._receive(20) != {"ready": True, "protocol": 1}:
                raise Error("Unsupported XiaoMan session handshake")
        except BaseException:
            self._stop(force=True)
            raise

    def _read(self):
        try:
            for line in self.native.stdout:
                self._messages.put(json.loads(line))
        except (OSError, UnicodeError, ValueError) as error:
            self._messages.put(error)
        finally:
            self._messages.put(ClosedError("XiaoMan process output closed; see session.log"))

    def _receive(self, seconds):
        try:
            message = self._messages.get(timeout=seconds)
        except queue.Empty as error:
            raise TimeoutError("XiaoMan command did not finish within its budget") from error
        if isinstance(message, BaseException):
            raise message
        return message

    def call(self, operation, *args, timeout=None):
        timeout = self._default_timeout if timeout is None else timeout
        if timeout <= 0:
            raise ValueError("timeout must be positive milliseconds")
        with self._lock:
            if self._closed:
                raise ClosedError("Browser is closed")
            self._next += 1
            fields = [str(self._next), operation, str(float(timeout))]
            fields.extend(str(value).encode("utf-8").hex() for value in args)
            try:
                self.native.stdin.write("\t".join(fields) + "\n")
                self.native.stdin.flush()
                message = self._receive(timeout / 1000 + 20)
            except (OSError, TimeoutError, ClosedError, KeyboardInterrupt):
                self._stop(force=True)
                raise
            if message.get("id") != self._next:
                self._stop(force=True)
                raise Error("XiaoMan command response identity mismatch")
            if not message["ok"]:
                raise Error(message["error"])
            return message["result"]

    def _stop(self, force=False):
        if self._closed:
            return
        self._closed = True
        try:
            if self.native is not None:
                if self.native.stdin is not None:
                    self.native.stdin.close()
                if force and self.native.poll() is None:
                    subprocess.run(["taskkill", "/PID", str(self.native.pid), "/T", "/F"],
                                   capture_output=True, check=False, timeout=30)
                try:
                    self.native.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    subprocess.run(["taskkill", "/PID", str(self.native.pid), "/T", "/F"],
                                   capture_output=True, check=False, timeout=30)
                    self.native.wait(timeout=30)
                if self._reader is not None:
                    self._reader.join(timeout=20)
                    if self._reader.is_alive():
                        raise Error("XiaoMan response reader did not stop")
                self.native.stdout.close()
        finally:
            self._stack.close()

    def close(self):
        if self._closed:
            return
        try:
            self.call("browser.close")
        finally:
            self._stop()
        if self.native.returncode != 0:
            raise Error(f"XiaoMan exited with {self.native.returncode}; see {self.output / 'session.log'}")
