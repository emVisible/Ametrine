"""向量库（Milvus）不可用时的统一异常类型。"""


class MilvusServiceUnavailable(RuntimeError):
    """Milvus 未启动或连接失败。

    由 main.py 的异常处理器翻译成 503 + 可行动说明，避免依赖解析阶段直接变成
    「服务内部错误（追踪码 …）」；调用方也可以捕获它做自己的清理或提示。
    """

    def __init__(self, message: str, retry_after: float = 5.0):
        super().__init__(message)
        self.retry_after = max(0.0, retry_after)
