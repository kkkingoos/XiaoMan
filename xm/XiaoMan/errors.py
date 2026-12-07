"""操作错误；网页脚本异常由 Page.page_errors 单独查询。"""
class Error(RuntimeError):
    pass

class TimeoutError(Error):
    pass

class ClosedError(Error):
    pass
