"""读取 xm 三层配置，保留原参数校验和实际字体选择。"""
import configparser
import copy
from datetime import datetime
import json
import math
import os
from pathlib import Path
import subprocess
from urllib.parse import urlsplit

CONFIG_ROOT = Path("config")

def require(condition, message):
    if not condition:
        raise ValueError(message)

def font_locale_script(language):
    """入口 UI 语言的 CJK 字体资源选择，复用到各泛型的公共偏好。"""
    tag = language.lower().split("-")
    if tag[0] == "zh":
        traditional = "hant" in tag or ("hans" not in tag and any(v in tag for v in ("tw", "hk", "mo")))
        return "hant" if traditional else "hans"
    return {"ja": "jpan", "ko": "hang"}.get(tag[0])

def font_defaults(language):
    """按语言选择 Windows 字体偏好顺序。"""
    # 来源：Chromium chrome/app/resources/locale_settings_win.grd。
    script = font_locale_script(language)
    if script in ("hans", "hant"):
        traditional = script == "hant"
        standard = ["Noto Sans TC", "Noto Sans CJK TC", "Microsoft JhengHei"] if traditional else ["Noto Sans SC", "Noto Sans CJK SC", "Microsoft YaHei"]
        serif = ["Noto Serif TC", "Noto Serif CJK TC", "PMingLiU"] if traditional else ["Noto Serif SC", "Noto Serif CJK SC", "SimSun"]
        fixed = ["MingLiU"] if traditional else ["NSimSun"]
    elif script == "jpan":
        standard = ["Noto Sans JP", "Noto Sans CJK JP", "Meiryo", "Yu Gothic"]
        serif = ["Noto Serif JP", "Noto Serif CJK JP", "Yu Mincho", "MS PMincho"]
        fixed = ["BIZ UDGothic", "MS Gothic"]
    elif script == "hang":
        standard = ["Noto Sans KR", "Noto Sans CJK KR", "Malgun Gothic"]
        serif, fixed = ["Noto Serif KR", "Noto Serif CJK KR", "Batang"], ["Gulimche"]
    else:
        standard, serif, fixed = ["Times New Roman"], ["Times New Roman"], ["Consolas"]
    return {"font_standard": standard, "font_serif": serif,
            "font_sans_serif": standard if script is not None else ["Arial"], "font_monospace": fixed}

def script_font_defaults(language):
    """脚本特定偏好独立于浏览器 UI 语言；缺少的泛型继续使用宿主公共偏好。"""
    result = {}
    for script, locale in (("hans", "zh-CN"), ("hant", "zh-TW"), ("jpan", "ja"), ("hang", "ko")):
        result[script] = {key.removeprefix("font_").replace("_", "-"): value
                          for key, value in font_defaults(locale).items()}
    for script, family in (("hans", "KaiTi"), ("hant", "DFKai-SB"), ("hang", "Gungsuh")):
        result[script]["cursive"] = [family]
    for script in ("cyrl", "grek"):
        result[script] = {"standard": ["Times New Roman"], "serif": ["Times New Roman"],
                          "sans-serif": ["Arial"], "monospace": ["Courier New"]}
    result["arab"] = {"sans-serif": ["Segoe UI"], "monospace": ["Courier New"]}
    result["deva"] = {"standard": ["Nirmala UI"], "serif": ["Nirmala UI"],
                      "sans-serif": ["Nirmala UI"], "monospace": ["Consolas"]}
    # 指定 Chrome152 默认未启用 Nastaliq 脚本；只有显式 aran 表才启用该选择。
    ui_cursive = result.get(font_locale_script(language), {}).get("cursive", ["Comic Sans MS"])
    result["zyyy"] = {"cursive": ui_cursive, "fantasy": ["Impact"], "math": ["Cambria Math"]}
    return result

def system_ui_font():
    """读取 Windows 当前消息框字体。"""
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command",
         "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false); "
         "Add-Type -AssemblyName System.Drawing; [System.Drawing.SystemFonts]::MessageBoxFont.Name"],
        capture_output=True, encoding="utf-8", check=True, timeout=20)
    value = result.stdout.strip()
    require(value and "\n" not in value, "Windows did not return a single system UI font family")
    return value

class Configuration:
    """配置模板不持有浏览器运行时状态。"""
    def __init__(self, launch, settings):
        self.launch = launch
        self.settings = settings

    @classmethod
    def load(cls, directory=None):
        directory = Path(directory if directory is not None else CONFIG_ROOT).resolve()
        sections = {}
        for name in ("browser", "context", "page"):
            path = directory / (name + ".ini")
            parser = configparser.ConfigParser(interpolation=None)
            parser.read_string(path.read_text(encoding="utf-8"), source=str(path))
            sections[name] = parser
        browser, context, page = (sections[name] for name in ("browser", "context", "page"))
        launch = dict(browser["launch"])
        launch["config_directory"] = str(directory)
        launch["output_root"] = str((directory / launch["output_root"]).resolve())
        settings = {"url": browser["run"]["url"], "wait_seconds": browser.getfloat("run", "wait_seconds"),
                    "timeout_seconds": context.getfloat("network", "timeout_seconds"),
                    "execution_timeout_seconds": page.getfloat("execution", "timeout_seconds"),
                    "trace": context.getboolean("trace", "enabled")}
        raw_proxy = context["network"]["proxy"].strip()
        settings["proxy"] = json.loads(raw_proxy) if raw_proxy else None
        for name in ("init_script", "result_script", "actions_file"):
            raw = browser["run"][name]
            settings[name] = str((directory / raw).resolve()) if raw else None
        for name in ("width", "height", "screen_x", "screen_y"):
            settings[name] = page.getint("environment", name)
        for name in ("device_pixel_ratio", "outer_width_ratio", "outer_height_ratio", "scrollbar_width", "scrollbar_height"):
            settings[name] = page.getfloat("environment", name)
        settings["color_gamut"] = page["environment"]["color_gamut"]
        settings["native_input"] = page.getboolean("environment", "native_input")
        settings["languages"] = json.loads(context["environment"]["languages"])
        for name in ("standard", "serif", "sans_serif", "monospace", "system_ui", "scripts"):
            raw = context["fonts"][name]
            settings["font_" + name] = None if raw == "auto" else json.loads(raw)
        return cls(launch, settings)

    def resolve(self, overrides=None):
        settings = copy.deepcopy(self.settings)
        if overrides:
            require(not set(overrides) - set(settings), f"Unknown settings: {set(overrides) - set(settings)}")
            settings.update(overrides)
        return resolve_settings(settings)

    def create_output(self):
        path = Path(self.launch["output_root"]) / datetime.now().strftime(self.launch["date_format"]) / "goto"
        path.mkdir(parents=True, exist_ok=False)
        for name in ("profile", "tmp"):
            (path / name).mkdir()
        return path


def resolve_proxy(proxy):
    """显式代理与固定 curl 一致；不从系统设置或环境变量推断。"""
    if proxy is None:
        return None
    require(isinstance(proxy, dict) and not set(proxy) - {"server", "bypass", "username", "password"},
            "proxy must contain server and optional bypass/username/password")
    server = proxy.get("server")
    require(isinstance(server, str) and server and server == server.strip()
            and not any(ord(c) < 32 or ord(c) == 127 for c in server), "Invalid proxy server")
    target = urlsplit(server)
    require(target.scheme in ("http", "https", "socks4", "socks4a", "socks5", "socks5h")
            and target.hostname and target.path in ("", "/") and not target.query and not target.fragment
            and target.username is None and target.password is None, "Use a proxy URL without path or credentials")
    # 触发 urllib 对非法端口的原校验；凭证使用独立字段。
    target.port
    for key in ("bypass", "username", "password"):
        if key in proxy:
            require(isinstance(proxy[key], str) and "\0" not in proxy[key], f"Invalid proxy {key}")
    require(not any(ord(c) < 32 or ord(c) == 127 for c in proxy.get("bypass", "")), "Invalid proxy bypass")
    require("password" not in proxy or "username" in proxy, "proxy password requires username")
    return copy.deepcopy(proxy)


def resolve_settings(settings, require_url=False):
    config = copy.deepcopy(settings)
    config["proxy"] = resolve_proxy(config["proxy"])
    if require_url:
        require(isinstance(config["url"], str) and config["url"], "Specify a URL, e.g. run.cmd https://example.com/")
        target = urlsplit(config["url"])
        require(target.scheme in ("http", "https") and target.hostname and not target.username and not target.password,
                      "Use an HTTP(S) URL without credentials")
    require(isinstance(config["trace"], bool), "trace must be a JSON boolean")
    for name in ("wait_seconds", "timeout_seconds", "execution_timeout_seconds"):
        value = config[name]
        require(type(value) in (int, float) and math.isfinite(value) and 0.001 <= value <= 3600,
                      f"{name} must be between 0.001 and 3600")
    for name in ("width", "height"):
        require(type(config[name]) is int and 1 <= config[name] <= 2147483647, f"Invalid {name}")
    for name in ("device_pixel_ratio", "scrollbar_width", "scrollbar_height"):
        value = config[name]
        require(type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 2147483647,
                      f"Invalid {name}")
    require(config["device_pixel_ratio"] > 0, "device_pixel_ratio must be positive")
    for axis in ("width", "height"):
        name = "outer_" + axis + "_ratio"
        ratio = config[name]
        require(type(ratio) in (int, float) and math.isfinite(ratio) and ratio > 0,
                      f"{name} must be finite and positive")
        dimension = config[axis] * ratio
        require(math.isfinite(dimension) and math.floor(dimension + 0.5) <= 2147483647,
                      f"outer_{axis} must fit in a CSS long")
    require(config["color_gamut"] in ("none", "srgb", "p3", "rec2020"), "Invalid color_gamut")
    for name in ("screen_x", "screen_y"):
        require(type(config[name]) is int and -2147483648 <= config[name] <= 2147483647,
                      f"{name} must fit in a CSS long")
    require(isinstance(config["native_input"], bool), "native_input must be a JSON boolean")
    languages = config["languages"]
    require(isinstance(languages, list) and 1 <= len(languages) <= 16 and all(
        isinstance(value, str) and 1 <= len(value) <= 64 and value.isascii()
        and all(part.isalnum() for part in value.split("-")) for value in languages),
        "languages must contain 1 to 16 nonempty ASCII language tags")
    explicit_font_generics = {name.removeprefix("font_").replace("_", "-")
                              for name in ("font_standard", "font_serif", "font_sans_serif", "font_monospace")
                              if config[name] is not None}
    for name, value in font_defaults(languages[0]).items():
        if config[name] is None:
            config[name] = value
        require(isinstance(config[name], list) and 1 <= len(config[name]) <= 16 and all(
            isinstance(font, str) and 1 <= len(font) <= 256 and "\0" not in font for font in config[name]),
            f"{name} must contain 1 to 16 nonempty font family names")
    if config["font_system_ui"] is None:
        config["font_system_ui"] = system_ui_font()
    require(isinstance(config["font_system_ui"], str) and 1 <= len(config["font_system_ui"]) <= 256
                  and "\0" not in config["font_system_ui"], "font_system_ui must be a nonempty font family name")
    if config["font_scripts"] is None:
        config["font_scripts"] = script_font_defaults(languages[0])
        # 用户显式公共家族优先于入口自带的脚本默认；显式脚本表则完全由调用者决定。
        for families in config["font_scripts"].values():
            for generic in explicit_font_generics:
                families.pop(generic, None)
        config["font_scripts"] = {script: families for script, families in config["font_scripts"].items() if families}
    require(isinstance(config["font_scripts"], dict), "font_scripts must be a JSON object")
    for script, families in config["font_scripts"].items():
        require(isinstance(script, str) and len(script) == 4 and script.isascii() and script.islower()
                      and script.isalpha() and isinstance(families, dict) and bool(families),
                      "font_scripts requires lowercase ISO 15924 script keys and nonempty generic maps")
        for generic, names in families.items():
            require(generic in ("standard", "serif", "sans-serif", "monospace", "cursive", "fantasy", "math")
                          and isinstance(names, list) and 1 <= len(names) <= 16 and all(
                              isinstance(font, str) and 1 <= len(font) <= 256 and "\0" not in font for font in names),
                          "font_scripts requires known generics and 1 to 16 nonempty family names")
    return config


def runtime_arguments(settings, output):
    """只转换原驱动参数；有序列表按原顺序展开。"""
    values = dict(settings, output=str(output))
    names = {"url": "url", "output": "output", "wait_seconds": "wait", "timeout_seconds": "timeout",
             "execution_timeout_seconds": "execution-timeout", "width": "width", "height": "height",
             "device_pixel_ratio": "dpr", "scrollbar_width": "scrollbar-width", "scrollbar_height": "scrollbar-height",
             "trace": "trace", "outer_width_ratio": "outer-width-ratio", "outer_height_ratio": "outer-height-ratio",
             "screen_x": "screen-x", "screen_y": "screen-y", "color_gamut": "color-gamut", "native_input": "native-input"}
    args = []
    for name, flag in names.items():
        value = values[name]
        args.extend(("--" + flag, str(value).lower() if type(value) is bool else str(value)))
    for name, flag in (("init_script", "init"), ("result_script", "result"), ("actions_file", "actions")):
        if values[name] is not None:
            args.extend(("--" + flag, str(values[name])))
    proxy = values["proxy"]
    args.extend(("--proxy", proxy["server"] if proxy is not None else ""))
    args.extend(("--proxy-bypass", proxy.get("bypass", "") if proxy is not None else ""))
    if proxy is not None:
        for name in ("username", "password"):
            if name in proxy:
                args.extend(("--proxy-" + name, proxy[name]))
    for value in values["languages"]:
        args.extend(("--language", value))
    for name in ("standard", "serif", "sans_serif", "monospace"):
        for family in values["font_" + name]:
            args.extend(("--font-" + name.replace("_", "-"), family))
    args.extend(("--font-system-ui", values["font_system_ui"]))
    for script, families in values["font_scripts"].items():
        for generic, names in families.items():
            for family in names:
                args.extend(("--font-script", script + ":" + generic + ":" + family))
    return args
