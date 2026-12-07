# XiaoMan

XiaoMan 是基于 Rust 驱动的 Windows x64 浏览器自动化工具，支持页面导航、JavaScript、元素定位、鼠标点击、等待响应、Cookie 和 Trace。通过 `import XiaoMan as xm` 使用。

## 安装与运行

需要 Windows x64、Python 3.11 或更高版本。在要使用的 Python 环境中执行：

&gt; **\[点击此处前往 Releases 下载最新编译版（含 exe 和依赖文件）]([https://github.com/kkkingoos/XiaoMan/releases)](<https://github.com/kkkingoos/XiaoMan/releases)**>)\*\*

```powershell
cd D:\xiaoman-main
python -m pip install --no-index --no-deps .\dist\xiaoman-0.1.0-py3-none-any.whl
python .\examples\local_smoke.py
```

已安装同版本时，为安装命令加上 `--force-reinstall`，更新到当前文件。

`local_smoke.py` 只访问本机随机端口，自动检查导航、真实点击、Fetch 响应、Trace 和关闭结果。

访问指定网址，也可等待一个可见元素：

```powershell
python .\examples\visit.py "https://example.com/"
python .\examples\visit.py "https://example.com/" --selector "h1"
```

示例按自身位置读取 `config/`，整个目录可以移动。`xiaoman.exe`、`libEGL.dll`、`libGLESv2.dll` 需要保持在同一目录。

## 基本用法

```python
import XiaoMan as xm

with xm.launch() as browser:
    with browser.new_context() as context:
        page = context.new_page()
        response = page.goto("https://example.com/")
        page.locator("h1").wait_for(state="visible")
        print(response.status, page.url, page.title())
        print(page.evaluate("() => ({width: innerWidth, height: innerHeight})"))
    print("运行材料目录：", browser.output_directory)
```

默认读取当前工作目录下 `config/` 中的三份配置，从发行目录运行即可使用外部配置。从其他目录运行时，传入 `config_dir=r"D:\xiaoman-main\config"`。`executable_path` 只覆盖运行文件路径，不改变配置目录。

等待响应时，先登记，再点击：

```python
with page.expect_response("**/api/search*", timeout=180000) as packet:
    page.locator("button.search").click()
print(packet.value.status, packet.value.json())
```

## 配置

| 文件                 | 内容                                     |
| -------------------- | ---------------------------------------- |
| `config/browser.ini` | 运行文件路径、输出根目录、命令行观察时长 |
| `config/context.ini` | Trace、网络超时、代理、语言和字体        |
| `config/page.ini`    | 脚本超时、窗口尺寸、输入和滚动条         |

配置文件使用 UTF-8。默认网络超时、脚本超时和命令行观察时长均为180秒；接口的 `timeout`、`wait_for_timeout` 使用毫秒。默认内窗口为1280×720，外窗口为1296×799。

需要代理时，在 `context.ini` 的 `[network]` 中设置 `proxy = {"server":"http://127.0.0.1:7897"}`，空值为直连；也可通过 `xm.launch(proxy={...})` 或 `browser.new_context(proxy={...})` 设置。

## Trace 与输出

Trace 默认开启，也可在创建上下文时显式设置。输出根目录通过 `output_root` 指定：

```python
with xm.launch(
    config_dir=r"D:\xiaoman-main\config",
    output_root=r"D:\Trace\xiaoman",
) as browser:
    with browser.new_context(trace=True) as context:
        page = context.new_page()
        page.goto("https://example.com/")
        # 在这里执行需要记录的页面操作。

    # 上下文关闭后，Trace 写入完成并导出已采集的资源。
    print("输出目录：", browser.output_directory)
    print("Trace 状态：", context.close_report["trace"])
```

每次运行创建 `<输出根>/<日期时间>/goto/`。未指定 `output_root` 时，使用 `browser.ini`，默认是 `D:/temp/xiaoman`。

| 输出位置                  | 内容                                 |
| ------------------------- | ------------------------------------ |
| `trace/<上下文编号>/`     | Trace 记录、索引和原始数据           |
| `resources/<上下文编号>/` | 本次实际采集的响应正文、图片等及索引 |
| `session.log`             | 运行诊断日志                         |
| `profile/`、`tmp/`        | 本次运行的临时文件                   |

配置文件开关位于 `context.ini` 的 `[trace] enabled = true`。代码传入的 `trace=True/False` 覆盖配置值；关闭记录使用 `browser.new_context(trace=False)`。

## 命令行与接口说明

```powershell
xm-run "https://example.com/" --config-dir .\config
xm-trace "D:\Trace\xiaoman\日期时间\goto\trace\上下文编号" summary
```

`summary` 检查 Trace 并显示记录数、完整状态、丢失数和写入失败数。也可使用 `python -m XiaoMan.trace TRACE目录 summary`。

完整接口、配置及使用范围见 [使用说明](xm/README.md)。目前每个会话支持一个活动顶层页面；`evaluate` 返回同步结果，不自动等待 Promise；键盘与填表接口尚未提供。

`config/` 统一存放配置，`xm/` 存放接口代码和使用说明，`dist/` 存放安装包，`examples/` 存放可运行示例。
