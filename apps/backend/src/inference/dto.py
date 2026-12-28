"""推理管理面的请求体。

刻意**不做白名单校验**参数（引擎名、量化格式、size 等）：那些是 xinference 自己的目录，
复制一份校验就是复制一份会过期的知识。我们只校验两件事：
形状（必须是对象、字段类型对）和 uid 规则（下面那条，因为我们必须先知道 uid 才能去轮 progress）。
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

# 与服务器同一条规则（`core/autostart.py:is_valid_model_uid` + normalize 的报错文案）：
# 最长 100，且不能以保留后缀 `-rep<number>` 结尾 —— 副本 uid 是服务器自己拼的，
# 我们占用它会让「查这个 uid 的实例」撞到不该撞的东西上。
_UID_RESERVED_SUFFIX = re.compile(r"-rep\d+$")
UID_MAX_LEN = 100

MODEL_TYPES = ("LLM", "embedding", "rerank", "image", "audio", "video")


class LaunchBody(BaseModel):
    model_name: str
    model_type: str = "LLM"
    model_uid: Optional[str] = None
    model_engine: Optional[str] = None
    size_in_billions: Optional[Any] = None
    model_format: Optional[str] = None
    quantization: Optional[str] = None
    max_model_len: Optional[int] = Field(default=None, ge=1)
    # 0 或负数会被服务器当成合法值往下传（实测 replica=0 曾被受理），
    # 所以我们这边先拒：副本数小于 1 没有任何意义，让它进去只是把错误推到远端。
    replica: Optional[int] = Field(default=None, ge=1)
    n_gpu: Optional[str] = None
    # 其余参数原样转发（peft、chat_wrapper、cpu_can_run…）。
    # 逐个字段化的话，每支持一个新参数都要改我们这边 —— 那正是「承诺不超过实现」的反面。
    extra: Optional[Dict[str, Any]] = None
    # 加载的同时登记为自启动：省掉「先加载、再去开 autostart」两次点击
    autostart: bool = False

    @field_validator("model_name")
    @classmethod
    def _name_not_blank(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("model_name 不能为空")
        return v

    @field_validator("model_type")
    @classmethod
    def _type_known(cls, v: str) -> str:
        if v not in MODEL_TYPES:
            raise ValueError(
                f"model_type 只接受 {'/'.join(MODEL_TYPES)} 之一，收到 {v!r}"
            )
        return v

    @field_validator("model_uid")
    @classmethod
    def _uid_rules(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not v.strip():
            return None
        v = v.strip()
        if len(v) > UID_MAX_LEN:
            raise ValueError(f"model_uid 最长 {UID_MAX_LEN} 字符")
        if _UID_RESERVED_SUFFIX.search(v):
            raise ValueError("model_uid 不能以保留后缀 -rep<number> 结尾")
        return v

    def to_launch_payload(self) -> Dict[str, Any]:
        """拼出 xinference `POST /v1/models` 的 body（None 一律不送）。"""
        payload: Dict[str, Any] = {
            "model_name": self.model_name,
            "model_type": self.model_type,
            "model_uid": self.model_uid or self.model_name,
        }
        for key in (
            "model_engine",
            "size_in_billions",
            "model_format",
            "quantization",
            "max_model_len",
            "replica",
            "n_gpu",
        ):
            value = getattr(self, key)
            if value is not None:
                payload[key] = value
        if self.extra:
            payload.update(self.extra)
        # 不要把 wait_ready 放进来：它是 **query 参数**（`restful_api.py:1474`
        # `wait_ready: bool = Query(True)`），塞进 body 会随 **kwargs 进 actor 方法，
        # 得到 `HTTP 500: <ActorRefMethod ...> got multiple values for keyword argument`。
        # 不等的策略在 service.start_launch 里用 ?wait_ready=false 实现。
        return payload

    def autostart_entry(self) -> Dict[str, Any]:
        return {"enabled": True, "launch": self.to_launch_payload()}


class InferenceModeBody(BaseModel):
    mode: Literal["local", "remote"]


class ProviderBody(BaseModel):
    name: str
    kind: str = "openai_compatible"
    base_url: str = ""
    api_key: str = ""
    extra: Dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("name 不能为空")
        if len(v) > 64:
            raise ValueError("name 最长 64 字符")
        return v

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        v = (v or "").strip()
        if v not in ("xinference", "openai_compatible", "opencode_go"):
            raise ValueError("kind 只接受 xinference / openai_compatible / opencode_go")
        return v


class ProviderPatchBody(BaseModel):
    name: Optional[str] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    extra: Optional[Dict[str, Any]] = None
    enabled: Optional[bool] = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        if not v:
            raise ValueError("name 不能为空")
        if len(v) > 64:
            raise ValueError("name 最长 64 字符")
        return v


class BindingBody(BaseModel):
    """兼容两种写法：旧 `{model_uid}`（= 默认本地 Xinference）与新 `{provider_id, model, params}`。"""

    model_uid: Optional[str] = None
    model: Optional[str] = None
    model_name: Optional[str] = None
    provider_id: Optional[int] = None
    params: Optional[Dict[str, Any]] = None
    # build 角色若手动选 OpenCode Go，必须显式确认降级（工具历史会被压平）。
    acknowledge_degraded: bool = False

    @model_validator(mode="after")
    def _model_present(self):
        chosen = (self.model or self.model_uid or "").strip()
        if not chosen:
            raise ValueError("model 不能为空")
        if len(chosen) > UID_MAX_LEN:
            raise ValueError(f"model 最长 {UID_MAX_LEN} 字符")
        self.model = chosen
        return self


class BuildVariantIn(BaseModel):
    id: str = Field(..., min_length=1, max_length=32)
    reasoning_effort: Optional[str] = Field(None, max_length=32)
    body: Optional[Dict[str, Any]] = None


class BuildCatalogModelIn(BaseModel):
    provider_id: Optional[int] = None
    model: str = Field(..., min_length=1, max_length=160)
    name: Optional[str] = Field(None, max_length=160)
    variants: List[BuildVariantIn] = Field(default_factory=list, max_length=32)
    default_variant: Optional[str] = Field(None, max_length=32)


class BuildCatalogIn(BaseModel):
    default_model: str = Field(..., min_length=1, max_length=160)
    models: List[BuildCatalogModelIn] = Field(..., min_length=1, max_length=100)
    acknowledge_degraded: bool = False


class CostSettingsIn(BaseModel):
    currency: str
    monthly_budget: Optional[float] = None

    @field_validator("currency")
    @classmethod
    def _currency(cls, v: str) -> str:
        v = (v or "").strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", v):
            raise ValueError("currency 必须是 3 位字母代码（如 USD、CNY）")
        return v

    @field_validator("monthly_budget")
    @classmethod
    def _monthly_budget(cls, v: Optional[float]) -> Optional[float]:
        if v is None:
            return None
        number = float(v)
        if not math.isfinite(number) or number <= 0:
            raise ValueError("monthly_budget 必须大于 0 的有限数字；留空表示不设预算")
        return number


class PriceIn(BaseModel):
    provider_id: int
    model: str
    input_price: float
    output_price: float
    cache_read_price: Optional[float] = None

    @field_validator("model")
    @classmethod
    def _model(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("model 不能为空")
        if len(v) > 160:
            raise ValueError("model 最长 160 字符")
        return v

    @field_validator("input_price", "output_price", "cache_read_price")
    @classmethod
    def _price(cls, v: Optional[float]) -> Optional[float]:
        if v is None:
            return None
        if isinstance(v, bool):
            raise ValueError("单价必须是非负有限数字")
        number = float(v)
        if not math.isfinite(number) or number < 0:
            raise ValueError("单价必须是非负有限数字")
        return number


class AutostartBody(BaseModel):
    enabled: bool = True
    priority: Optional[int] = None
    max_retries: Optional[int] = Field(default=None, ge=1)
    retry_interval_seconds: Optional[int] = Field(default=None, ge=1)
