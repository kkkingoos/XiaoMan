"""定位 XiaoMan 运行文件并准备会话环境。"""
import os
from pathlib import Path
import shutil


def executable(configuration):
    value = configuration.launch["executable"]
    path = Path(value)
    if not path.is_absolute():
        path = Path(configuration.launch["config_directory"]) / path
        if not path.is_file() and Path(value).name == value:
            found = shutil.which(value)
            if found is not None:
                path = Path(found)
    if not path.is_file():
        raise FileNotFoundError(
            f"XiaoMan executable not found: {path}. "
            "Set launch(executable_path=...) or browser.ini [launch] executable; "
            "check the executable path and required runtime files.")
    return path.resolve()


def environment(output):
    # 会话只继承运行所需的系统环境变量。
    names = {"systemroot", "windir", "systemdrive", "comspec", "pathext",
             "processor_architecture", "number_of_processors"}
    env = {key: value for key, value in os.environ.items() if key.lower() in names}
    system = Path(os.environ["SystemRoot"])
    env["PATH"] = os.pathsep.join(str(path) for path in (system / "System32", system))
    for key, name in (("TEMP", "tmp"), ("TMP", "tmp"), ("HOME", "profile"), ("USERPROFILE", "profile")):
        folder = output / name
        folder.mkdir(exist_ok=True)
        env[key] = str(folder)
    return env
