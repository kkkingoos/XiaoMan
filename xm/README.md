# XiaoMan 使用说明

使用 `import XiaoMan as xm` 操作浏览器、页面和元素。需要 Windows x64、Python 3.11 或更高版本。

## 安装与初始化

在发行目录中安装：

```powershell
python -m pip install --no-index --no-deps .\dist\xiaoman-0.1.0-py3-none-any.whl
```

已安装同版本时，加上 `--force-reinstall` 更新到当前文件。

需要修改接口代码时，可使用 `python -m pip install --no-build-isolation --no-deps -e .\xm`，当前环境需已有 setuptools>=64。

```python
import XiaoMan as xm

with xm.launch() as browser:
    with browser.new_context() as context:
        context.add_init_script("window.hostReady = true")
        page = context.new_page()
        response = page.goto("https://example.com/")
        print(response.status, page.title())
        print(page.evaluate("[innerWidth, innerHeight]"))
    print(browser.output_directory)
```

初始化脚本在后续顶层文档的 HTML 执行前生效，不会追溯修改已经运行的页面。`with` 退出时自动关闭对应页面、上下文和浏览器。

`xm.launch()` 支持：

| 参数 | 用途 |
| --- | --- |
| `config_dir` | 三份 INI 所在的目录，省略时读取当前工作目录下的 `config/` |
| `executable_path` | 指定 `xiaoman.exe`，覆盖配置中的路径 |
| `output_root` | 指定本次材料的输出根目录 |
| `proxy` | 代理设置，`None` 为显式直连 |

`xiaoman.exe`、`libEGL.dll`、`libGLESv2.dll` 放在同一目录。INI 中裸文件名先在配置目录查找，再查 PATH；带目录的相对路径以该 INI 为基准。显式传入的 `executable_path` 相对于当前工作目录。路径不存在时抛出 `FileNotFoundError`。

## 配置

配置文件均为 UTF-8：

| 文件 | 内容 |
| --- | --- |
| `browser.ini` | 运行文件、输出根、日期格式、默认网址、观察时长与可选脚本/动作文件 |
| `context.ini` | Trace、网络超时、代理、语言与字体 |
| `page.ini` | 脚本超时、窗口尺寸、屏幕坐标、色域、输入与滚动条 |

三份配置统一放在发行目录的 `config/`，代码目录和安装包中不再保存副本。上述示例从发行目录运行；从其他目录运行时，传入 `config_dir=r"D:\xiaoman-main\config"`。也可复制外部三份配置到自己的目录，再通过 `config_dir` 读取。配置覆盖顺序为 INI → `new_context(**settings)` → `new_page(**settings)`；页面只允许覆盖 `page.ini` 对应字段。

INI 时长单位为秒；接口的 `timeout`、`wait_for_timeout` 和 `polling` 使用毫秒。默认网络超时、单次脚本超时和命令行观察均为180秒；持续会话时长由自己的等待和关闭操作决定。

默认内窗口为1280×720，外窗口为1296×799。字体 `auto` 自动选择字体；有序字体列表及脚本字体表使用 JSON。语言、字体、Trace 和网络设置属于上下文。

## 页面操作与等待响应

```python
page.locator("button.search").wait_for(state="visible")
with page.expect_response("**/api/search*", timeout=180000) as packet:
    page.locator("button.search").click()
response = packet.value
print(response.status, response.json())
```

等待响应时，先登记，再执行触发请求的操作。匹配支持网址 glob 或接收 `Response` 的判断函数。匹配响应头后，`body()` 继续等待正文完成；正文错误、记录截断或导航后记录失效会报错。

## 代理

在 `context.ini` 中配置，空值保持直连：

```ini
[network]
timeout_seconds = 180
proxy = {"server":"http://127.0.0.1:7897"}
```

也可传入 `xm.launch(proxy={...})` 或 `browser.new_context(proxy={...})`。`None` 表示显式直连。

代理支持 `server`，可选 `bypass`、`username`、`password`。服务器地址需包含协议，支持 HTTP、HTTPS、SOCKS4/4a、SOCKS5/5h；SOCKS5h 在代理端解析域名。凭证使用独立字段。

`bypass` 使用逗号分隔的主机、域名或 IP/CIDR，例如 `localhost,127.0.0.0/8`；空值表示全部经代理。设置覆盖文档、重定向、子资源、Fetch/XHR、子窗口、Worker 和 WebSocket。代理失败会报错，不自动改为直连，不自动读取系统代理。

## Trace 与运行材料

Trace 默认开启，在创建上下文时设置 `browser.new_context(trace=True)`，关闭记录使用 `trace=False`。无需单独启动或停止记录。

通过 `xm.launch(output_root=...)` 指定输出根目录；默认读取 `browser.ini`，通常为 `D:/temp/xiaoman`。每次运行自动新建 `<输出根>/<日期时间>/goto/`，通过 `browser.output_directory` 取得实际路径。

| 位置 | 内容 |
| --- | --- |
| `trace/<上下文编号>/` | Trace 的 JSON、JSONL、索引和原始数据 |
| `resources/<上下文编号>/` | 实际采集的响应正文、图片等和索引 |
| `session.log` | 诊断日志 |
| `profile/`、`tmp/` | 临时运行文件 |

关闭上下文会完成 Trace 写入并导出已采集的资源。使用 `with` 或显式 `context.close()` 关闭后，`context.close_report` 提供 Trace 和资源导出状态；其中 `trace` 包含 `complete`、`events`、`dropped`、`write_failed`，关闭记录时为 `None`。

```powershell
xm-run "https://example.com/" --config-dir .\config
xm-trace "D:\temp\xiaoman\日期时间\goto\trace\上下文编号" summary
python -m XiaoMan.trace "D:\temp\xiaoman\日期时间\goto\trace\上下文编号" records --limit 20
```

## 接口与使用范围

| 对象 | 接口 |
| --- | --- |
| Browser | `new_context`、`contexts`、`output_directory`、`close`、with |
| BrowserContext | `new_page`、`pages`、`add_init_script`、`cookies`、`set_cookie`、`add_cookies`、`clear_cookies`、`close`、with |
| Page | `goto`、`reload`、`url`、`title`、`content`、`evaluate`、`page_errors`、`set_default_timeout`、`close`、with |
| 等待 | `wait_for_load_state`、`wait_for_function`、`wait_for_timeout`、`wait_for_response`、`expect_response` |
| Locator | CSS 查询、`count`、`first`、`nth`、`text_content`、`inner_text`、`get_attribute`、`bounding_box`、`is_visible`、`wait_for`、`click` |
| Mouse | `move`、`click`、`down`、`up`、`wheel` |
| Response | `url`、`status`、`ok`、`headers`、`header_values`、`request_method`、`body`、`text`、`json` |

当前每个会话支持一个活动顶层页面。`new_page()` 后先 `goto()`，再执行需要文档的操作；导航另一个页面前需关闭当前活动页面。

`evaluate` 接受 JavaScript 表达式、源码或函数字符串，可传 JSON 参数，返回 JSON 可表达的同步结果；`undefined` 对应 `None`。不自动等待 Promise，`wait_for_function` 需要同步条件；`wait_for_load_state` 支持 `commit`、`domcontentloaded`、`load`。

Locator 每次操作重新查询元素，单元素操作要求严格匹配。点击会等待可见、滚动并发送鼠标输入；当前没有完整的稳定性、遮挡和 disabled 自动等待。键盘和填表接口尚未提供。

实时等包支持当前文档的 Fetch/XHR，尚未提供所有资源类型的实时网络事件或请求拦截。导航响应可读取状态和响应头，暂未提供导航正文读取；页面 HTML 可使用 `page.content()`。

`add_cookies` 每项需要 `url/name/value`，可选 `domain/path/secure/httpOnly/sameSite/expires`；`set_cookie(url, raw)` 使用原始 Cookie 字符串。
