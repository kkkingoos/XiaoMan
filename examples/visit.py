"""使用同目录配置访问网址，可按 CSS 选择器等待可见元素。"""
import argparse
from pathlib import Path

import XiaoMan as xm

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("url", help="要访问的 HTTP/HTTPS 地址")
parser.add_argument("--selector", help="等待该 CSS 选择器可见")
args = parser.parse_args()
root = Path(__file__).resolve().parent.parent

with xm.launch(config_dir=root / "config") as browser:
    with browser.new_context() as context:
        page = context.new_page()
        response = page.goto(args.url)
        if args.selector:
            page.locator(args.selector).wait_for(state="visible")
        print("状态码：", response.status)
        print("当前地址：", page.url)
        print("页面标题：", page.title())
        print("窗口尺寸：", page.evaluate("() => ({width: innerWidth, height: innerHeight})"))
    print("运行材料目录：", browser.output_directory)
