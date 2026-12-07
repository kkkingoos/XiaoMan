#!/usr/bin/env python3
"""运行 XiaoMan 并保存页面结果、资源与 Trace。"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
import time

from ._config import Configuration, require, resolve_settings, runtime_arguments
from ._runtime import environment, executable


def arguments(configuration, argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", nargs="?", help="HTTP(S) URL; overrides the configuration")
    parser.add_argument("--config-dir", type=Path, help="directory containing browser.ini, context.ini and page.ini")
    parser.add_argument("--executable", type=Path, help="path to xiaoman.exe")
    parser.add_argument("--output-root", type=Path, help="runtime materials root; defaults to browser.ini")
    parser.add_argument("--config", type=Path, help="JSON overrides; relative file paths are relative to this config")
    parser.add_argument("--wait", type=float, dest="wait_seconds", help="real observation seconds (default: 180)")
    parser.add_argument("--timeout", type=float, dest="timeout_seconds", help="network and non-observation budget; total is wait + timeout (default: 180s)")
    parser.add_argument("--proxy", type=json.loads, default=argparse.SUPPRESS, help='explicit proxy JSON, e.g. {"server":"http://127.0.0.1:7897"}; null for direct')
    parser.add_argument("--execution-timeout", type=float, dest="execution_timeout_seconds", help="maximum seconds per script execution (default: 180)")
    parser.add_argument("--init", dest="init_script", type=Path, help="UTF-8 JS before each top-level document's HTML")
    parser.add_argument("--result", dest="result_script", type=Path, help="UTF-8 JS evaluated after observation; must return a string")
    parser.add_argument("--actions", dest="actions_file", type=Path, help="UTF-8 tab-separated host actions after observation: click/script, sample/script, wait/seconds")
    parser.add_argument("--trace", action=argparse.BooleanOptionalAction, default=None, help="save unified Trace and downloaded bytes (default: on)")
    parser.add_argument("--width", type=int)
    parser.add_argument("--height", type=int)
    parser.add_argument("--dpr", type=float, dest="device_pixel_ratio")
    parser.add_argument("--outer-width-ratio", type=float, help="host outer/inner width ratio (default: 1296/1280)")
    parser.add_argument("--outer-height-ratio", type=float, help="host outer/inner height ratio (default: 936/843)")
    parser.add_argument("--screen-x", type=int, help="explicit host window X position in CSS pixels (default: 0)")
    parser.add_argument("--screen-y", type=int, help="explicit host window Y position in CSS pixels (default: 0)")
    parser.add_argument("--color-gamut", choices=("none", "srgb", "p3", "rec2020"), help="explicit virtual display color gamut")
    parser.add_argument("--native-input", action=argparse.BooleanOptionalAction, default=None, help="use the context native input-device snapshot (default: on)")
    parser.add_argument("--scrollbar-width", type=float)
    parser.add_argument("--scrollbar-height", type=float)
    parser.add_argument("--language", action="append", dest="languages", help="preferred language; repeat in priority order (default: zh-CN, zh)")
    for family in ("standard", "serif", "sans-serif", "monospace"):
        parser.add_argument("--font-" + family, action="append", help="native font family preference; repeat in priority order")
    parser.add_argument("--font-system-ui", help="system UI font family (default: read Windows MessageBoxFont)")
    parser.add_argument("--font-scripts", type=json.loads, help="JSON map of script to generic font family lists; overrides script defaults")
    options = vars(parser.parse_args(argv))
    options.pop("config_dir")
    for key, target in (("executable", "executable"), ("output_root", "output_root")):
        value = options.pop(key)
        if value is not None:
            configuration.launch[target] = str(value.resolve())
    config = dict(configuration.settings)
    supplied = options.pop("config")
    override = {}
    if supplied is not None:
        supplied = supplied.resolve(strict=True)
        override = json.loads(supplied.read_text(encoding="utf-8"))
        require(isinstance(override, dict), "Run configuration must be a JSON object")
        require(not set(override) - set(config), f"Unknown run settings: {set(override) - set(config)}")
        config.update(override)
    for name in ("init_script", "result_script", "actions_file"):
        if config[name] is not None:
            base = supplied.parent if name in override else Path(configuration.launch["config_directory"])
            config[name] = str(base / config[name])
    if "proxy" in options:
        config["proxy"] = options.pop("proxy")
    config.update({name: str(value.resolve()) if isinstance(value, Path) else value
                   for name, value in options.items() if value is not None})
    config = resolve_settings(config, require_url=True)
    for name in ("init_script", "result_script", "actions_file"):
        if config[name] is not None:
            config[name] = str(Path(config[name]).resolve(strict=True))
            Path(config[name]).read_text(encoding="utf-8-sig")
    config["output"] = str(Path(configuration.launch["output_root"]) / datetime.now().strftime(configuration.launch["date_format"]) / "goto")
    return config


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")


def no_reparse(path):
    require(not path.is_symlink() and not (path.lstat().st_file_attributes & 0x400), f"Reparse point in output: {path}")


def prepare_output(path, configuration):
    run_root = Path(configuration.launch["output_root"])
    date_format = configuration.launch["date_format"]
    relative = path.resolve().relative_to(run_root.resolve())
    require(len(relative.parts) == 2 and relative.name == "goto", "Website output must be a dated goto directory under the configured output root")
    parsed = datetime.strptime(relative.parts[0], date_format)
    require(parsed.strftime(date_format) == relative.parts[0], "Invalid output date format")
    # 保留原输出目录校验，避免改写已有访问材料。
    for parent in (run_root, path.parent, path):
        if parent.exists():
            no_reparse(parent)
    path.mkdir(parents=True, exist_ok=False)


def export_resources(output, *, trace_directory=None, resource_directory=None):
    """离线拼接实际记录的响应原字节，不重新请求资源。"""
    from .trace import Trace
    trace = Trace(trace_directory if trace_directory is not None else output / "trace", diagnostic=True)
    directory = resource_directory if resource_directory is not None else output / "resources"
    directory.mkdir(parents=True)
    groups = {}
    for row in trace.records:
        if row["request"] is not None and row.get("hop") is not None:
            key = (row["request"], row["hop"])
            group = groups.setdefault(key, {"request": key[0], "hop": key[1], "url": None, "operations": set()})
            if row.get("url") is not None:
                group["url"] = row["url"]
            group["operations"].add(row["operation"])
    records = []
    for key, group in groups.items():
        operations = group.pop("operations")
        group["body"] = None
        if operations & {"response_body", "response_body_end"}:
            info, data = trace.body(*key, "response")
            filename = "r" + key[0] + "-hop" + key[1] + ".bin"
            (directory / filename).write_bytes(data)
            group.update(file=filename, body=info)
        if operations & {"cache_body", "cache_body_end"}:
            info, data = trace.body(*key, "cache")
            filename = "r" + key[0] + "-hop" + key[1] + "-cache.bin"
            (directory / filename).write_bytes(data)
            group.update(cache_file=filename, cache_body=info)
        records.append(group)
    result = {"trace_complete": trace.complete, "responses": records, "issues": trace.issues,
              "meaning": "Original entity bytes; file/body records network input, cache_file/cache_body records cached delivery. Compressed data stays compressed; incomplete transfers contain only the observed prefix."}
    save(directory / "index.json", result)
    return {"index": str(directory / "index.json"), "responses": len(records),
            "saved_bodies": sum("file" in row for row in records),
            "saved_cache_bodies": sum("cache_file" in row for row in records), "valid": not trace.issues}


def visit(settings, env, program):
    from .trace import READ_ERRORS
    output = Path(settings["output"])
    print(f"Website output: {output}", flush=True)
    args = [str(program), *runtime_arguments(settings, output)]
    started = time.perf_counter()
    receipt = {"settings": settings, "rebuilt": False, "command": args, "success": False, "actual_wait": False}
    with (output / "run.log").open("wb") as log:
        process = subprocess.Popen(args, cwd=program.parent, env=env, stdout=log, stderr=subprocess.STDOUT)
        receipt["pid"] = process.pid
        try:
            process.wait(timeout=settings["wait_seconds"] + settings["timeout_seconds"] + 20)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            receipt["interrupted"] = True
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, timeout=30)
            process.wait(timeout=30)
        finally:
            receipt.update(exit=process.returncode, actual_wait=process.returncode is not None,
                           seconds=time.perf_counter() - started)
            report = output / "report.json"
            receipt["success"] = process.returncode == 0 and report.is_file() and json.loads(report.read_text(encoding="utf-8")).get("success") is True
            if settings["trace"] and (output / "trace").is_dir():
                try:
                    receipt["resources"] = export_resources(output)
                except READ_ERRORS as error:
                    receipt["resource_export_error"] = str(error)
            save(output / "run-status.json", receipt)
    sys.stdout.buffer.write((output / "run.log").read_bytes())
    sys.stdout.buffer.flush()
    print(f"Report: {output / 'report.json'}", flush=True)
    return 0 if receipt["success"] else 1


def main(argv=None, *, executable_path=None):
    config_parser = argparse.ArgumentParser(add_help=False)
    config_parser.add_argument("--config-dir", type=Path)
    config_options, _ = config_parser.parse_known_args(argv)
    configuration = Configuration.load(config_options.config_dir)
    if executable_path is not None and config_options.config_dir is None:
        configuration.launch["executable"] = str(Path(executable_path).resolve())
    settings = arguments(configuration, argv)
    program = executable(configuration)
    output = Path(settings["output"])
    prepare_output(output, configuration)
    return visit(settings, environment(output), program)


def cli():
    try:
        return main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(f"Run error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(cli())
