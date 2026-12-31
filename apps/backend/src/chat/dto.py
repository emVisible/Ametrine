from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator
from src.config import max_history_messages, max_prompt_chars
from src.llm.dto.chat import ChatMessage
from src.attachments import AttachmentIn, MAX_ATTACHMENTS


class E2eeMemoryContextIn(BaseModel):
    """客户端本轮临时解密的 E2EE 记忆；仅注入当前 prompt，不持久化。"""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")
    text: str = Field(..., min_length=1, max_length=2000)


class ChatRAGOptions(BaseModel):
    database_name: str = "default"
    collection_name: str = "default"


class AmyScopeIn(BaseModel):
    # Memory Core/UX：知识库默认 OFF；只有用户显式打开（auto/explicit）才检索。
    mode: Literal["auto", "explicit", "off"] = "off"
    sources: list[ChatRAGOptions] = Field(default_factory=list, max_length=50)


class ChatOptions(BaseModel):
    stream: bool = True
    voice_reply: bool = False


class AmyMetricIn(BaseModel):
    event: Literal[
        "citation_open",
        "scope_changed",
        "intent_overridden",
        "task_confirmed",
        "task_cancelled",
        "memory_confirmed",
        "stop_requested",
        "thread_abandoned",
    ]
    conversation_id: Optional[str] = Field(None, max_length=64)
    turn_id: Optional[str] = Field(None, max_length=64)
    task_id: Optional[str] = Field(None, max_length=64)
    intent: Optional[str] = Field(None, max_length=32)
    index: Optional[int] = Field(None, ge=0, le=1000)
    detail: Optional[str] = Field(None, max_length=200)


class ChatRequest(BaseModel):
    conversation_id: Optional[str] = None
    # 原来这里还允许 "agent"，但仓库里没有任何 agent 运行时：请求带 mode="agent"
    # 会静默走 llm 分支，并把 mode 原样写进 message.meta —— API 承诺了一个不存在的能力。
    # 删掉这个取值之后，pydantic 直接给 422，不需要再手写拒绝。
    mode: Literal["llm", "rag"] = "llm"
    # Amy 统一入口：surface=amy 时走意图/范围/引用/提案编排；旧客户端不传则保持 llm/rag 原行为。
    surface: Literal["chat", "amy"] = "chat"
    intent: Optional[Literal["answer", "research", "task", "memory"]] = None
    scope: Optional[AmyScopeIn] = None
    memory_mode: Optional[Literal["auto", "inject_only", "off"]] = None
    companion_id: Optional[str] = Field(None, max_length=32)
    project_id: Optional[str] = Field(None, max_length=64)
    # PA 共享工作区上下文（与 project_id 兼容并存，优先 workspace_id）。
    workspace_id: Optional[str] = Field(None, max_length=64)
    # 显式 @ 引用（与 Build 共用 ContextResolver；仅显式选择才注入）。
    context_refs: list[dict] = Field(default_factory=list, max_length=20)
    # E2EE 路线 A：客户端本地解密后的记忆只在本次请求临时提供，不落库/不写消息 meta。
    e2ee_memory: list[E2eeMemoryContextIn] = Field(default_factory=list, max_length=12)
    # 显式深度检索：复用多查询/多轮证据路径；默认关闭，保证快路径延迟。
    deep: bool = False
    # 入侧预算：与 /api/llm/* 同一组上限（同一个配置键，不另立口径）
    message: str = Field(..., min_length=1, max_length=max_prompt_chars)
    chat_history: list[ChatMessage] = Field(
        default_factory=list, max_length=max_history_messages
    )
    attachments: list[AttachmentIn] = Field(
        default_factory=list, max_length=MAX_ATTACHMENTS
    )
    # system_prompt 这个字段已删：路由从来只认库里那个账号写好的偏好，
    # 客户端自带的同名字段故意不采信（那是防注入的一条边界）。
    # 留着它就等于在 API 上挂一个"你可以覆盖系统提示"的假承诺。
    rag: Optional[ChatRAGOptions] = None
    options: ChatOptions = Field(default_factory=ChatOptions)

    @model_validator(mode="after")
    def _cap_ephemeral_e2ee(self):
        if sum(len(item.text) for item in self.e2ee_memory) > 6000:
            raise ValueError("e2ee_memory 明文总长度不能超过 6000")
        return self


class ChatResponse(BaseModel):
    conversation_id: Optional[str] = None
    content: str
    references: list = Field(default_factory=list)

