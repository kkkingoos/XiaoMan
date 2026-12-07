import XiaoMan as xm

with xm.launch(
    config_dir=r"D:\xiaoman-main\config",
    output_root=r"D:\Trace\xiaoman",
) as browser:
    with browser.new_context(trace=True) as context:
        page = context.new_page()
        page.goto("https://www.google.com.hk/")

        print(page.title())
        # 后续点击、执行脚本等操作会自动记录。

        result = page.evaluate(
            "() => ({width: innerWidth, height: innerHeight})"
        )
        print("窗口尺寸：", result)
        # 离开 context 的 with 后，完成 Trace 写盘和资源导出。
        print("输出目录：", browser.output_directory)
