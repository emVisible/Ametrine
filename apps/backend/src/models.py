from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Sequence,
    LargeBinary,
    String,
    Text,
    BigInteger,
    UniqueConstraint,
    Index,
    text,
    text as sa_text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from src.client import Base


class Role(Base):
    __tablename__ = "role"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, unique=True, index=True)
    members = relationship("User", back_populates="role")


class TenantRole(Base):
    """租户自定义角色：在基础角色之上追加一组显式能力包。"""

    __tablename__ = "tenant_role"
    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name = Column(String(64), nullable=False)
    permissions = Column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    created_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_tenant_role_name"),
    )


class User(Base):
    __tablename__ = "user"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(30), unique=True, index=True, nullable=False)
    password = Column(String(256), nullable=False)

    email = Column(String(255), unique=True, index=True, nullable=True)
    avatar_url = Column(String(500), nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    last_login_at = Column(DateTime(timezone=True), nullable=True)

    role_id = Column(Integer, ForeignKey("role.id"), default=1)
    role = relationship("Role", back_populates="members")

    # 会话吊销用的代号，随「身份相关字段」变更而自增。
    # 为什么需要它：JWT 是无状态的，改角色/停用账号在令牌有效期内**不会**把任何人踢下线，
    # 而在此之前唯一的吊销手段是轮换 SECRET_KEY —— 那会把所有账号一起登出。
    # 令牌里带 `tv`，校验时和库里的值比一次，就等于把「吊销」变成一个每次请求都会看的判断。
    # server_default 必须有：这个列要出现在既有账号的行上，而 lifespan 的 create_all
    # 不会给已存在的表补列（补列靠迁移），没有默认值的 NULL 会让每次校验都要特判。
    token_version = Column(Integer, nullable=False, server_default="0", default=0)

    # 个人档案租户（Tenant.mode='personal'）的稳定持久归属；成员租户由 tenant_member 表达。
    personal_tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # 活动租户是会话/请求上下文状态，不再落库（User.tenant_id 列已迁移删除）。
    # 仍通过 tenant_id 属性保持服务层读取形状：优先本次会话 apply_active_tenant，
    # 其次当前 RLS 请求上下文租户，最后回落到自己的个人租户。
    @property
    def tenant_id(self):
        raw = self.__dict__.get("_active_tenant_id")
        if raw is not None:
            return int(raw)
        try:
            from src.rls import current_rls_context

            tid, bypass = current_rls_context()
            if tid is not None and not bypass:
                return int(tid)
        except Exception:  # noqa: BLE001 导入期/无上下文环境
            pass
        personal = self.__dict__.get("personal_tenant_id")
        return int(personal) if personal is not None else None

    @tenant_id.setter
    def tenant_id(self, value):
        self.__dict__["_active_tenant_id"] = (
            int(value) if value is not None else None
        )

    daily_token_limit = Column(Integer, default=100000)
    daily_token_used = Column(Integer, default=0)
    monthly_token_limit = Column(Integer, default=3000000)
    monthly_token_used = Column(Integer, default=0)
    total_token_used = Column(BigInteger, default=0)

    preferences = Column(JSONB, default=dict)
    system_prompt = Column(Text, nullable=True)

    milvus_collection_prefix = Column(String(64), nullable=True)

    conversations = relationship("Conversation", back_populates="user")
    memory_items = relationship("MemoryItem", back_populates="user")
    audio_assets = relationship("AudioAsset", back_populates="user")


# src/models.py — Tenant
class Tenant(Base):
    __tablename__ = "tenant"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, unique=True, index=True)
    # C 端与 B 端共用一个租户模型；差别在业务入口与数据范围，不在能力。
    mode = Column(String(16), nullable=False, server_default="knowledge",
                  default="knowledge")

    database_id = Column(Integer, ForeignKey("database.id"), unique=True, nullable=True)
    database = relationship(
        "Database",
        back_populates="tenant",
        cascade="all, delete",
        foreign_keys=[database_id],
    )
    acl_epoch = Column(Integer, nullable=False, default=0, server_default="0")
    # 租户工作区允许根策略：null = 继承服务端共享根；[] = 仅各用户自己的托管命名空间。
    allowed_roots = Column(JSONB, nullable=True)


class Database(Base):
    __tablename__ = "database"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, unique=True, index=True)
    description = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    is_active = Column(Boolean, default=True)
    # 知识库归属租户（新模型：一个租户可拥有多个库）；Tenant.database_id 保留为旧单库绑定兼容。
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # 密级：public < internal < confidential < restricted；子级取路径上最高密级。
    classification = Column(
        String(16), nullable=False, default="internal", server_default="internal"
    )

    tenant = relationship(
        "Tenant",
        back_populates="database",
        uselist=False,
        foreign_keys="Tenant.database_id",
    )
    __table_args__ = (
        CheckConstraint(
            "classification IN ('public','internal','confidential','restricted')",
            name="ck_database_classification",
        ),
    )
    collections = relationship(
        "Collection", back_populates="database", cascade="all, delete"
    )


class Collection(Base):
    __tablename__ = "collection"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, unique=True, index=True)
    description = Column(String, nullable=True)
    # False = 独立权限（不继承知识库级授权，只认本集合/文档显式授权与租户管理员）
    inherit_acl = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    classification = Column(
        String(16), nullable=False, default="internal", server_default="internal"
    )

    documents = relationship(
        "Document", back_populates="collection", cascade="all, delete"
    )
    database_id = Column(Integer, ForeignKey("database.id"), index=True)
    database = relationship("Database", back_populates="collections")
    __table_args__ = (
        CheckConstraint(
            "classification IN ('public','internal','confidential','restricted')",
            name="ck_collection_classification",
        ),
    )


class Document(Base):
    __tablename__ = "document"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    title = Column(String, index=True)
    uploader = Column(String, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    meta = Column(JSONB, nullable=True)
    # 知识治理字段：版本、状态与有效期。旧文档迁移后缺省为 active / 无有效期。
    doc_group_id = Column(String(64), nullable=True, index=True)
    version_label = Column(String(64), nullable=True)
    status = Column(
        String(16), nullable=False, default="active", server_default=text("'active'")
    )
    valid_from = Column(DateTime(timezone=True), nullable=True)
    valid_to = Column(DateTime(timezone=True), nullable=True)
    source_url = Column(String(1024), nullable=True)
    language = Column(String(16), nullable=True)
    domain = Column(String(64), nullable=True, index=True)
    tags = Column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    normalized_hash = Column(String(64), nullable=True, index=True)
    superseded_by = Column(String(64), nullable=True)
    supersedes_id = Column(String(64), nullable=True)
    inherit_acl = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    classification = Column(
        String(16), nullable=False, default="internal", server_default="internal"
    )

    collection_id = Column(Integer, ForeignKey("collection.id"), index=True)
    collection = relationship("Collection", back_populates="documents")
    chunks = relationship(
        "DocumentChunk", back_populates="document", cascade="all, delete"
    )
    __table_args__ = (
        CheckConstraint(
            "classification IN ('public','internal','confidential','restricted')",
            name="ck_document_classification",
        ),
        Index(
            "uq_document_active_group",
            "collection_id",
            "doc_group_id",
            unique=True,
            postgresql_where=text(
                "status = 'active' AND doc_group_id IS NOT NULL"
            ),
        ),
    )


class DocumentChunk(Base):
    __tablename__ = "document_chunk"

    __table_args__ = (
        Index("ix_document_chunk_content_trgm", "content",
              postgresql_using="gin", postgresql_ops={"content": "gin_trgm_ops"}),
    )

    id = Column(Integer, primary_key=True, index=True)
    content = Column(Text)
    # 停用而不删除：向量侧没有 enabled 标量字段（集合 schema 是既有的，
    # 加字段要重建集合），所以排除放在读取正文这一层（chunk_get_many_service），
    # 检索召回的 (doc_id, chunk_id) 到那里查不到行就等于不存在。
    # 用 server_default 是为了让已有的 9 条历史分块默认参与检索，而不是全部消失。
    enabled = Column(Boolean, nullable=False, server_default=text("true"))
    # 分块结构元数据：标题路径、块序号、页码与归一化内容哈希。
    section_path = Column(Text, nullable=True)
    ordinal = Column(Integer, nullable=True)
    page = Column(Integer, nullable=True)
    content_hash = Column(String(64), nullable=True, index=True)
    # False = 分块级独立/受限 ACL；默认继承文档权限。
    inherit_acl = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    # 分块 ACL 的内容锚点（重分块时迁移权限；待映射的进 fail-closed 待复核）
    acl_anchor = Column(JSONB, nullable=False, default=dict,
                        server_default=text("'{}'::jsonb"))

    doc_id = Column(UUID(as_uuid=True), ForeignKey("document.id"), index=True)
    document = relationship("Document", back_populates="chunks")


class KbIngestJob(Base):
    """知识库异步入库/重建/导入任务（复用 jobs/queue 原语）。"""

    __tablename__ = "kb_ingest_job"

    id = Column(String(40), primary_key=True)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="SET NULL"), nullable=True, index=True
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True, index=True
    )
    collection_id = Column(
        Integer, ForeignKey("collection.id", ondelete="CASCADE"), nullable=False, index=True
    )
    document_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    job_type = Column(String(24), nullable=False, default="upload")
    filename = Column(String(255), nullable=True)
    source_path = Column(String(1024), nullable=True)
    payload = Column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    status = Column(String(16), nullable=False, default="pending", index=True)
    attempts = Column(Integer, nullable=False, default=0)
    max_attempts = Column(Integer, nullable=False, default=3)
    available_at = Column(DateTime(timezone=True), server_default=func.now())
    locked_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(Text, nullable=True)
    result = Column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class KbReviewCandidate(Base):
    """知识库重复/版本冲突待审阅候选；只标记，不自动删除或覆盖文档。"""

    __tablename__ = "kb_review_candidate"

    id = Column(String(40), primary_key=True)
    tenant_id = Column(Integer, ForeignKey("tenant.id", ondelete="SET NULL"), nullable=True, index=True)
    user_id = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True, index=True)
    collection_id = Column(
        Integer, ForeignKey("collection.id", ondelete="CASCADE"), nullable=False, index=True
    )
    document_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    matched_document_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    matched_chunk_id = Column(Integer, nullable=True)
    kind = Column(String(32), nullable=False, default="near_duplicate")
    score = Column(Float, nullable=True)
    status = Column(String(16), nullable=False, default="pending", index=True)
    detail = Column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Conversation(Base):
    __tablename__ = "conversation"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    title = Column(String, index=True)
    mode = Column(String, index=True, default="llm")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    archived_at = Column(DateTime(timezone=True), nullable=True)
    meta = Column(JSONB, nullable=True)

    user = relationship("User", back_populates="conversations")
    user_id = Column(Integer, ForeignKey("user.id"), nullable=True, index=True)
    messages = relationship(
        "Message", back_populates="conversation", cascade="all, delete"
    )
    tool_calls = relationship(
        "ToolCall", back_populates="conversation", cascade="all, delete"
    )


class Message(Base):
    __tablename__ = "message"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    role = Column(String, index=True)
    content = Column(Text)
    status = Column(String, index=True, default="done")
    model = Column(String, nullable=True)
    token_usage = Column(JSONB, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    meta = Column(JSONB, nullable=True)

    conversation_id = Column(
        UUID(as_uuid=True), ForeignKey("conversation.id"), index=True
    )
    conversation = relationship("Conversation", back_populates="messages")


class MessageFeedback(Base):
    """一条消息最多一条反馈：差评是「未解决」的主视图，光靠 status 分不出答对答错。

    刻意不往 message 上加 `feedback_score` 之类的汇总列 —— 那正是
    `user.*_token_used` 的成因：有人读、没人写。这里只有这一张表是事实源。

    级联走**数据库**（`ondelete="CASCADE"`）：`message_conversation_id_fkey` 实测是
    NO ACTION，删会话是靠 ORM 关系上的 cascade 完成的，而这张表没有 ORM 关系，
    所以必须由 FK 自己带走，否则删一条带反馈的消息会被外键当场挡死。
    """

    __tablename__ = "message_feedback"

    message_id = Column(
        UUID(as_uuid=True),
        ForeignKey("message.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # 'up' | 'down'。没有中间值：反馈的价值在于能筛，不在于打分刻度。
    verdict = Column(String, nullable=False)
    # 「错在哪」比「错了」值钱，所以留正文；但可以空。
    note = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class MemoryItem(Base):
    __tablename__ = "memory_item"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    scope = Column(String, index=True, default="personal")
    content = Column(Text)
    sensitivity = Column(String, index=True, default="normal")
    enabled = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    meta = Column(JSONB, nullable=True)

    user = relationship("User", back_populates="memory_items")
    user_id = Column(Integer, ForeignKey("user.id"), nullable=True, index=True)
    source_message_id = Column(
        UUID(as_uuid=True), ForeignKey("message.id"), nullable=True
    )


class ToolCall(Base):
    __tablename__ = "tool_call"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    tool_name = Column(String, index=True)
    input = Column(JSONB, nullable=True)
    output_summary = Column(Text, nullable=True)
    status = Column(String, index=True, default="pending")
    risk_level = Column(String, index=True, default="low")
    requires_confirmation = Column(Boolean, default=False)
    confirmed_by = Column(Integer, ForeignKey("user.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    finished_at = Column(DateTime(timezone=True), nullable=True)
    meta = Column(JSONB, nullable=True)

    conversation_id = Column(
        UUID(as_uuid=True), ForeignKey("conversation.id"), index=True
    )
    message_id = Column(UUID(as_uuid=True), ForeignKey("message.id"), nullable=True)
    conversation = relationship("Conversation", back_populates="tool_calls")


class AudioAsset(Base):
    __tablename__ = "audio_asset"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    purpose = Column(String, index=True)
    path = Column(String)
    sha256 = Column(String, index=True)
    duration_ms = Column(Integer, nullable=True)
    transcript = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    meta = Column(JSONB, nullable=True)

    user = relationship("User", back_populates="audio_assets")
    user_id = Column(Integer, ForeignKey("user.id"), nullable=True, index=True)
    message_id = Column(UUID(as_uuid=True), ForeignKey("message.id"), nullable=True)


class UserDatabasePermission(Base):
    __tablename__ = "user_database_permission"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    database_id = Column(
        Integer, ForeignKey("database.id", ondelete="CASCADE"), nullable=False
    )
    can_read = Column(Boolean, default=True)
    can_write = Column(Boolean, default=False)
    can_manage = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    user = relationship("User", backref="database_permissions")
    database = relationship("Database", backref="user_permissions")


class TenantMember(Base):
    __tablename__ = "tenant_member"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role = Column(String, default="member")  # owner, admin, member
    # 密级许可：成员在该租户内可读取/写入的最高密级（默认 internal）。
    clearance = Column(
        String(16), nullable=False, default="internal", server_default="internal"
    )
    # 可选自定义角色（追加能力包；基础角色仍由 role 表达）。
    custom_role_id = Column(
        Integer,
        ForeignKey("tenant_role.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    tenant = relationship("Tenant", backref="members")
    user = relationship("User", backref="tenant_memberships")

    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id"),
        CheckConstraint(
            "role IN ('owner','admin','member')", name="ck_tenant_member_role"
        ),
        CheckConstraint(
            "clearance IN ('public','internal','confidential','restricted')",
            name="ck_tenant_member_clearance",
        ),
    )


class InferenceRoleBinding(Base):
    """本系统用哪个模型充当 llm / embedding / rerank。

    这是**唯一**一张属于 Ametrine 的推理配置表。刻意只存指向关系：
    模型清单、运行状态、显存、launch 参数、维度全部由 xinference 的 API 现算
    （`/v1/models`、`/status`、`/v1/autostart/models`、`/v1/models/{type}/{name}/versions`），
    抄一份进库就是第二个事实源 —— `user.*_token_used` 那三个「有人读、没人写」的死列
    就是这么来的。

    主键就是 role：一个角色只能有一个当前模型，这条约束由数据库保证，
    而不是靠代码记得先去重。
    """

    __tablename__ = "inference_role_binding"

    role = Column(String(16), primary_key=True)
    # 本地模式与远端模式各保存一套绑定，切换模式不丢另一套；主键 (role, mode)。
    mode = Column(String(16), primary_key=True, default="local", server_default="local")
    model_uid = Column(String(128), nullable=False)
    # 只为界面显示与审计；真相仍以 model_uid 在服务端查到的为准。
    model_name = Column(String(128), nullable=False, default="")
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    updated_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    # 远程 provider 接入（2026-12）：null = 旧行为（本地 Xinference，用 .env 地址）。
    provider_id = Column(
        Integer, ForeignKey("inference_provider.id", ondelete="RESTRICT"), nullable=True
    )
    params = Column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )


class InferenceProvider(Base):
    """一处远程/本地的模型服务接入点。

    密钥只存密文（AES-256-GCM，AAD 绑定 provider id）与后 4 位掩码；
    明文只在构造请求句柄那一刻解出来，不进快照、不进日志、不进任何响应。
    """

    __tablename__ = "inference_provider"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(64), nullable=False, unique=True)
    kind = Column(String(32), nullable=False, default="openai_compatible")
    base_url = Column(String(512), nullable=False, default="")
    enabled = Column(Boolean, nullable=False, default=True)
    extra = Column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    credential_ciphertext = Column(LargeBinary, nullable=True)
    credential_nonce = Column(LargeBinary, nullable=True)
    credential_hint = Column(String(32), nullable=False, default="")
    credential_key_version = Column(Integer, nullable=False, default=1)
    tenant_id = Column(Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True)
    created_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class InferenceUsage(Base):
    """每次推理/嵌入/重排的用量台账。只记计量字段，不存 prompt 与回答正文。

    null 与 0 语义不同：null = 这次没拿到（或没问 provider 要），0 = provider 明确给 0。
    断流/超时仍可能被计费，所以缺失记 `usage_source='missing'`，不写 0。
    """

    __tablename__ = "inference_usage"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    request_id = Column(String(64), nullable=False)
    user_id = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    conversation_id = Column(String(64), nullable=True)
    origin = Column(String(16), nullable=False, default="chat", server_default="chat")
    role = Column(String(16), nullable=False)
    provider_id = Column(
        Integer, ForeignKey("inference_provider.id", ondelete="SET NULL"), nullable=True
    )
    provider_kind = Column(String(32), nullable=False, default="")
    model = Column(String(160), nullable=False, default="")
    input_tokens = Column(BigInteger, nullable=True)
    output_tokens = Column(BigInteger, nullable=True)
    cache_read_tokens = Column(BigInteger, nullable=True)
    cache_write_tokens = Column(BigInteger, nullable=True)
    reasoning_tokens = Column(BigInteger, nullable=True)
    usage_source = Column(String(16), nullable=False, default="missing")
    raw_usage = Column(JSONB, nullable=True)
    latency_ms = Column(Integer, nullable=True)
    status = Column(String(16), nullable=False, default="ok")
    error_class = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_inference_usage_user_created", "user_id", "created_at"),
        Index("ix_inference_usage_provider_created", "provider_id", "created_at"),
    )




class PersonalLedger(Base):
    """Append-only personal truth. One chain per tenant; `payload` is the row."""

    __tablename__ = "personal_ledger"

    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), primary_key=True
    )
    seq = Column(BigInteger, primary_key=True)
    id = Column(String(32), nullable=False)
    prev = Column(String(64), nullable=False)
    hash = Column(String(64), nullable=False)
    occurred_at = Column(DateTime(timezone=True), nullable=False)
    recorded_at = Column(DateTime(timezone=True), nullable=False)
    actor = Column(String(64), nullable=False)
    source = Column(String(32), nullable=False)
    kind = Column(String(16), nullable=False)
    text = Column(Text, nullable=False)
    valid_from = Column(DateTime(timezone=True), nullable=False)
    valid_until = Column(DateTime(timezone=True), nullable=True)
    provenance = Column(JSONB, nullable=False, default=dict)
    payload = Column(JSONB, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(),
                        nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_personal_ledger_tenant_id"),
        Index("ix_personal_ledger_tenant_time", "tenant_id", "occurred_at"),
        Index("ix_personal_ledger_tenant_kind", "tenant_id", "kind"),
        Index("ix_personal_ledger_text_trgm", "text",
              postgresql_using="gin", postgresql_ops={"text": "gin_trgm_ops"}),
    )


class PersonalHouse(Base):
    """Read-only snapshot of the old house truth (cards/crystals/rooms).

    Amy's house API never wrote through HTTP; keeping one JSON snapshot is
    honest about that boundary and avoids pretending six write models exist.
    """
    __tablename__ = "personal_house"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenant.id"), nullable=False,
                       unique=True, index=True)
    source = Column(String(255), nullable=False, default="house/truth.db")
    imported_at = Column(DateTime(timezone=True), server_default=func.now())
    data = Column(JSONB, nullable=False, default=dict)


class PersonalJob(Base):
    """One explicit batch/ingest operation. Synchronous today, but recorded.

    There is no hidden queue: the request either finishes the batch or marks it
    failed. The row exists so operators can see what was attempted and why.
    """
    __tablename__ = "personal_job"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenant.id"), nullable=False, index=True)
    kind = Column(String(16), nullable=False)
    status = Column(String(16), nullable=False, default="running")
    requested_at = Column(DateTime(timezone=True), server_default=func.now())
    finished_at = Column(DateTime(timezone=True), nullable=True)
    rows = Column(Integer, nullable=False, default=0)
    error = Column(String(500), nullable=True)
    meta = Column(JSONB, nullable=False, default=dict)


class PersonalMemoryItem(Base):
    """Derived, rebuildable memory card projection (source of truth: personal_ledger)."""

    __tablename__ = "personal_memory_item"

    id = Column(String(40), primary_key=True)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    space = Column(String(64), nullable=False, default="user_core", server_default="user_core")
    memory_type = Column(String(24), nullable=False)
    status = Column(String(24), nullable=False, default="candidate", index=True)
    review_status = Column(String(24), nullable=False, default="pending")
    origin = Column(String(24), nullable=False, default="inferred")
    trust_level = Column(
        String(16), nullable=False, default="caution", server_default="caution"
    )
    tainted = Column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    title = Column(String(200), nullable=False, default="")
    text = Column(Text, nullable=False)
    summary = Column(String(500), nullable=False, default="")
    entity_key = Column(String(120), nullable=True, index=True)
    evidence = Column(JSONB, nullable=False, default=list, server_default=sa_text("'[]'::jsonb"))
    valid_from = Column(DateTime(timezone=True), nullable=True)
    valid_until = Column(DateTime(timezone=True), nullable=True)
    observed_at = Column(DateTime(timezone=True), nullable=True)
    recorded_at = Column(DateTime(timezone=True), nullable=True)
    confidence = Column(Float, nullable=False, default=0.5)
    importance = Column(Float, nullable=False, default=0.5)
    decay_class = Column(String(24), nullable=False, default="fact")
    use_count = Column(Integer, nullable=False, default=0)
    cited_count = Column(Integer, nullable=False, default=0)
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    pinned = Column(Boolean, nullable=False, default=False)
    certified = Column(Boolean, nullable=False, default=False)
    certified_at = Column(DateTime(timezone=True), nullable=True)
    supersedes_id = Column(String(40), nullable=True, index=True)
    superseded_by_id = Column(String(40), nullable=True, index=True)
    conflict_group = Column(String(40), nullable=True, index=True)
    conflict_note = Column(Text, nullable=True)
    due_at = Column(DateTime(timezone=True), nullable=True)
    review_due_at = Column(DateTime(timezone=True), nullable=True)
    auto_accept_at = Column(DateTime(timezone=True), nullable=True)
    content_hash = Column(String(64), nullable=False)
    version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_personal_memory_item_scope", "tenant_id", "status", "space", "memory_type"),
        Index("ix_personal_memory_item_used", "tenant_id", "last_used_at"),
        Index(
            "ix_personal_memory_item_text_trgm",
            "text",
            postgresql_using="gin",
            postgresql_ops={"text": "gin_trgm_ops"},
        ),
    )


class PersonalMemoryJob(Base):
    """Persistent queue/ledger for background memory extraction and maintenance."""

    __tablename__ = "personal_memory_job"

    id = Column(String(40), primary_key=True)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_type = Column(String(32), nullable=False)
    source_kind = Column(String(32), nullable=False, default="")
    source_id = Column(String(160), nullable=False, default="")
    dedupe_key = Column(String(255), nullable=False, unique=True, index=True)
    status = Column(String(16), nullable=False, default="pending", index=True)
    run_after = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    attempts = Column(Integer, nullable=False, default=0)
    max_attempts = Column(Integer, nullable=False, default=3)
    locked_at = Column(DateTime(timezone=True), nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(Text, nullable=True)
    payload = Column(JSONB, nullable=False, default=dict, server_default=sa_text("'{}'::jsonb"))
    result_summary = Column(JSONB, nullable=False, default=dict, server_default=sa_text("'{}'::jsonb"))
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_personal_memory_job_due", "status", "run_after"),
        Index("ix_personal_memory_job_user_due", "user_id", "status", "run_after"),
    )


class PersonalMemoryFeedback(Base):
    """User/agent feedback on a memory item (helpful/stale/wrong/corrected)."""

    __tablename__ = "personal_memory_feedback"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    item_id = Column(
        String(40),
        ForeignKey("personal_memory_item.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    signal = Column(String(16), nullable=False)
    source_kind = Column(String(24), nullable=False, default="")
    source_id = Column(String(160), nullable=False, default="")
    note = Column(String(500), nullable=False, default="")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("ix_personal_memory_feedback_item", "tenant_id", "item_id", "created_at"),
    )


class PersonalCompanion(Base):
    """User-owned companion profile; relationship memories live in relationship:<id>."""

    __tablename__ = "personal_companion"

    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), primary_key=True
    )
    companion_id = Column(String(32), primary_key=True)
    name = Column(String(50), nullable=False)
    tagline = Column(String(500), nullable=False, default="", server_default="")
    color = Column(String(24), nullable=False, default="rose", server_default="rose")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    archived_at = Column(DateTime(timezone=True), nullable=True)


class PersonalMemoryEmbedding(Base):
    """Derived, disposable embedding cache for memory items (never exported/backed up)."""

    __tablename__ = "personal_memory_embedding"

    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), primary_key=True
    )
    item_id = Column(
        String(40),
        ForeignKey("personal_memory_item.id", ondelete="CASCADE"),
        primary_key=True,
    )
    identity = Column(String(160), primary_key=True)
    content_hash = Column(String(64), nullable=False)
    dim = Column(Integer, nullable=False, default=0)
    vector = Column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PersonalMemoryUsage(Base):
    """Per-user daily LLM extraction budget counters (keyed by local calendar day)."""

    __tablename__ = "personal_memory_usage"

    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), primary_key=True
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    day = Column(String(10), primary_key=True)
    llm_calls = Column(Integer, nullable=False, default=0, server_default="0")
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_personal_memory_usage_day", "user_id", "day"),
    )


class InferenceSetting(Base):
    """全局推理设置：模式（local 本地优先 / remote 远端 Provider）与成本预算。

    currency / monthly_budget 是成本报表与月度预算的唯一设置源；金额只按
    已配置的远端模型单价估算，不是账单。monthly_budget=None 表示不设预算。
    """

    __tablename__ = "inference_setting"

    id = Column(Integer, primary_key=True)
    mode = Column(String(16), nullable=False, default="local", server_default="local")
    currency = Column(String(8), nullable=False, default="USD", server_default="USD")
    monthly_budget = Column(Float, nullable=True)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    updated_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)


class AgentSetting(Base):
    """全局 Agent 能力策略（单行 JSONB）：mode/tool_groups/permission/approval/budgets。"""

    __tablename__ = "agent_setting"

    id = Column(Integer, primary_key=True)
    policy = Column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    updated_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)


class InferencePrice(Base):
    """远端模型单价：每百万 token，按 (provider_id, model) 唯一。

    价格是查询时计价的唯一真相源；inference_usage 只存 token 事实，不抄价格。
    cache_read_price 为空时，缓存命中输入也按 input_price 计。
    """

    __tablename__ = "inference_price"

    id = Column(Integer, primary_key=True, autoincrement=True)
    provider_id = Column(
        Integer,
        ForeignKey("inference_provider.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    model = Column(String(160), nullable=False)
    input_price = Column(Float, nullable=False, default=0.0)
    output_price = Column(Float, nullable=False, default=0.0)
    cache_read_price = Column(Float, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "provider_id", "model", name="uq_inference_price_provider_model"
        ),
    )


class ActivityEvent(Base):
    """自动采集的活动脊：聊天、检索、构建、产物、插件操作的统一时间线。

    刻意不写进 `personal_ledger`：账本是人工确认过的追加链，这里只是系统观察到的事实。
    两者通过 `ref_id` / `payload` 互链，不互相冒充。
    """

    __tablename__ = "activity_event"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True, index=True
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind = Column(String(32), nullable=False, index=True)
    actor = Column(String(64), nullable=False, default="")
    summary = Column(Text, nullable=False, default="")
    conversation_id = Column(String(64), nullable=True, index=True)
    session_id = Column(String(64), nullable=True, index=True)
    ref_id = Column(String(64), nullable=True, index=True)
    payload = Column(JSONB, nullable=False, default=dict,
                     server_default=text("'{}'::jsonb"))
    occurred_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    created_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_activity_event_user_time", "user_id", "occurred_at"),
        Index("ix_activity_event_tenant_time", "tenant_id", "occurred_at"),
        Index("ix_activity_event_session", "session_id", "occurred_at"),
    )


class AuthzGroup(Base):
    """租户内授权组（批量授权主体）。"""

    __tablename__ = "authz_group"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name = Column(String(120), nullable=False)
    created_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_authz_group_name"),)


class AuthzGroupMember(Base):
    __tablename__ = "authz_group_member"
    group_id = Column(
        UUID(as_uuid=True),
        ForeignKey("authz_group.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class AuthzRelation(Base):
    """ReBAC-lite 授权关系：subject 通过 relation 对 resource 获得能力。"""

    __tablename__ = "authz_relation"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    resource_type = Column(String(32), nullable=False, index=True)
    resource_id = Column(String(128), nullable=False, index=True)
    relation = Column(String(16), nullable=False)
    subject_type = Column(String(16), nullable=False)
    subject_id = Column(String(128), nullable=False)
    condition = Column(JSONB, nullable=False, default=dict,
                       server_default=text("'{}'::jsonb"))
    expires_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "resource_type",
            "resource_id",
            "relation",
            "subject_type",
            "subject_id",
            name="uq_authz_relation_grant",
        ),
        Index(
            "ix_authz_relation_lookup",
            "tenant_id",
            "resource_type",
            "resource_id",
        ),
        Index(
            "ix_authz_relation_subject",
            "tenant_id",
            "resource_type",
            "relation",
            "subject_type",
            "subject_id",
        ),
    )


class BreakGlassRequest(Base):
    """平台管理员临时读取租户内容的申请/审批记录（默认拒绝，限时+审计）。"""

    __tablename__ = "break_glass_request"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    operator_user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    scope_type = Column(String(32), nullable=False, server_default="tenant")
    scope_id = Column(String(128), nullable=True)
    reason = Column(String(1000), nullable=False)
    status = Column(String(16), nullable=False, server_default="pending", index=True)
    approved_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    decision_note = Column(String(500), nullable=False, server_default="")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))

    __table_args__ = (
        Index("ix_break_glass_operator_tenant", "operator_user_id", "tenant_id", "status"),
    )


class BuildWorkspace(Base):
    """一个构建项目：dsh runtime 的 cwd 与产物的根目录。

    `path` 保留为实际挂载/运行目录（兼容旧数据）；`root_path` 是用户选定并经白名单
    校验的项目根（旧数据回填为 path）。`capabilities` 是项目默认能力（网络/额外只读根/
    git/write），会话可在允许范围内覆盖。
    """

    __tablename__ = "build_workspace"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True, index=True
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name = Column(String(120), nullable=False, default="Build")
    path = Column(String(1024), nullable=False)
    root_path = Column(String(1024), nullable=False, default="", server_default="")
    slug = Column(String(120), nullable=False, default="", server_default="")
    capabilities = Column(JSONB, nullable=False, default=dict,
                          server_default=text("'{}'::jsonb"))
    status = Column(String(16), nullable=False, default="active")
    kind = Column(String(16), nullable=False, default="project",
                  server_default="project")
    parent_workspace_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_workspace.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    archived_at = Column(DateTime(timezone=True), nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))

    __table_args__ = (
        UniqueConstraint("root_path", name="uq_build_workspace_root_path"),
    )


class LocalReferenceRoot(Base):
    """用户显式授权给引用的本地只读根；只存路径元数据，不向用户目录写任何文件。"""

    __tablename__ = "local_reference_root"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True, index=True
    )
    path = Column(String(1024), nullable=False)
    name = Column(String(200), nullable=False, default="")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    revoked_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index(
            "uq_local_reference_root_active",
            "user_id",
            "path",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )


class BuildGitCredential(Base):
    """加密保存的 git 凭据（明文只在 broker 响应里出现，不进 env/文件/日志）。"""

    __tablename__ = "build_git_credential"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True, index=True
    )
    provider = Column(String(32), nullable=False, default="github")
    host = Column(String(255), nullable=False)
    credential_ciphertext = Column(LargeBinary, nullable=True)
    credential_nonce = Column(LargeBinary, nullable=True)
    credential_hint = Column(String(32), nullable=False, default="")
    credential_key_version = Column(Integer, nullable=False, default=1)
    created_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("user_id", "provider", "host", name="uq_build_git_credential_host"),
    )


class BuildSession(Base):
    """一次构建对话。id 同时是 dsh 侧 sessionId（dsh 的会话日志归 dsh 所有）。"""

    __tablename__ = "build_session"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_workspace.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True, index=True
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title = Column(String(200), nullable=False, default="Build session")
    # build = 正式 build profile；creator = 插件开发（cordis preset，dev profile）
    kind = Column(String(16), nullable=False, default="build")
    preset = Column(String(32), nullable=False, default="standard")
    task_id = Column(
        UUID(as_uuid=True),
        ForeignKey("pa_task.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    status = Column(String(16), nullable=False, default="idle")
    model = Column(String(160), nullable=False, default="")
    pinned = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    archived = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    auto_title = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))


class BuildRun(Base):
    """一轮用户提示。取消 = 终止 runtime 进程，所以中断也要留下可解释的状态。"""

    __tablename__ = "build_run"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    session_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_session.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status = Column(String(16), nullable=False, default="running")
    task_id = Column(
        UUID(as_uuid=True),
        ForeignKey("pa_task.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    started_at = Column(DateTime(timezone=True), server_default=func.now())
    finished_at = Column(DateTime(timezone=True), nullable=True)
    error = Column(Text, nullable=True)
    usage = Column(JSONB, nullable=False, default=dict,
                   server_default=text("'{}'::jsonb"))
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))


class BuildEvent(Base):
    """归一化后的 dsh session 事件。dsh 的 JSONL 是原始事实，这里是对外可读的投影。"""

    __tablename__ = "build_event"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    session_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_session.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    run_id = Column(
        UUID(as_uuid=True), ForeignKey("build_run.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    seq = Column(BigInteger, nullable=False)
    type = Column(String(64), nullable=False, index=True)
    payload = Column(JSONB, nullable=False, default=dict,
                     server_default=text("'{}'::jsonb"))
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("session_id", "seq", name="uq_build_event_session_seq"),
    )


class BuildInteraction(Base):
    """dsh 向人发起的请求：审批与提问。回答前 runtime 会一直等。"""

    __tablename__ = "build_interaction"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    session_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_session.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    run_id = Column(
        UUID(as_uuid=True), ForeignKey("build_run.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    kind = Column(String(16), nullable=False)
    request_id = Column(String(128), nullable=False)
    payload = Column(JSONB, nullable=False, default=dict,
                     server_default=text("'{}'::jsonb"))
    status = Column(String(16), nullable=False, default="pending", index=True)
    response = Column(JSONB, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    answered_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("session_id", "request_id", name="uq_build_interaction_request"),
    )


class BuildInput(Base):
    """构建会话的用户输入队列：排队消息落库，进程重启不丢；steer/继续也走同一账本。"""

    __tablename__ = "build_input"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    session_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_session.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    run_id = Column(
        UUID(as_uuid=True), ForeignKey("build_run.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    mode = Column(String(16), nullable=False, default="queue")
    status = Column(String(16), nullable=False, default="pending", index=True)
    attachments = Column(JSONB, nullable=False, default=list,
                         server_default=text("'[]'::jsonb"))
    error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    delivered_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))
    text = Column(Text, nullable=False, default="")

    __table_args__ = (
        Index("ix_build_input_session_status", "session_id", "status"),
    )


class Artifact(Base):
    """构建产物索引。只登记路径与指纹，正文留在 workspace。"""

    __tablename__ = "artifact"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    session_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_session.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    workspace_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_workspace.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True, index=True
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    path = Column(String(1024), nullable=False)
    title = Column(String(255), nullable=False, default="")
    kind = Column(String(32), nullable=False, default="file")
    size = Column(BigInteger, nullable=False, default=0)
    sha256 = Column(String(64), nullable=False, default="")
    kb_document_id = Column(UUID(as_uuid=True), nullable=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True, index=True)
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("session_id", "path", name="uq_artifact_session_path"),
    )


class ArtifactVersion(Base):
    """产物不可变内容快照（改前/删前/恢复前）；正文存快照目录，库内只存索引。"""

    __tablename__ = "artifact_version"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    artifact_id = Column(
        UUID(as_uuid=True),
        ForeignKey("artifact.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    workspace_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_workspace.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    path = Column(String(1024), nullable=False)
    size = Column(BigInteger, nullable=False, default=0)
    sha256 = Column(String(64), nullable=False, default="")
    storage_key = Column(String(255), nullable=False, unique=True)
    reason = Column(String(32), nullable=False, default="pre_edit")
    note = Column(String(200), nullable=False, default="")
    created_by = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class PaTask(Base):
    """PA 任务聚合根：TaskSpec/状态投影/关联 BuildSession；任务事实只在这里。"""

    __tablename__ = "pa_task"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True, index=True
    )
    title = Column(String(200), nullable=False, default="Task")
    goal = Column(Text, nullable=False, default="")
    acceptance = Column(JSONB, nullable=False, default=list,
                        server_default=text("'[]'::jsonb"))
    origin = Column(JSONB, nullable=False, default=dict,
                    server_default=text("'{}'::jsonb"))
    project_ref = Column(JSONB, nullable=False, default=dict,
                         server_default=text("'{}'::jsonb"))
    context_refs = Column(JSONB, nullable=False, default=list,
                          server_default=text("'[]'::jsonb"))
    context_text = Column(Text, nullable=True)
    capability_profile = Column(String(32), nullable=False, default="full")
    model_binding = Column(String(32), nullable=False, default="build")
    network = Column(JSONB, nullable=True)
    budget = Column(JSONB, nullable=False, default=dict,
                    server_default=text("'{}'::jsonb"))
    approval_policy = Column(String(16), nullable=False, default="standard")
    proactive = Column(JSONB, nullable=True)
    stage = Column(String(24), nullable=False, default="queued", index=True)
    # deprecated: 旧单会话指针；新代码用 workspace_id/session_id，保留兼容读取。
    build_session_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    workspace_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_workspace.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    session_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_session.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    ended_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))


class PaTaskEvent(Base):
    """任务 append-only 时间线（状态变化/报告/输入/注意力/证据/控制）。"""

    __tablename__ = "pa_task_event"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    task_id = Column(
        UUID(as_uuid=True),
        ForeignKey("pa_task.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    seq = Column(BigInteger, nullable=False)
    type = Column(String(64), nullable=False, index=True)
    payload = Column(JSONB, nullable=False, default=dict,
                     server_default=text("'{}'::jsonb"))
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("task_id", "seq", name="uq_pa_task_event_task_seq"),
    )


class PaTaskInput(Base):
    """Amy/用户→任务输入；requestId 幂等与 delivered/read 跟踪。"""

    __tablename__ = "pa_task_input"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    task_id = Column(
        UUID(as_uuid=True),
        ForeignKey("pa_task.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    request_id = Column(String(128), nullable=True, index=True)
    kind = Column(String(16), nullable=False, default="message")
    attachments = Column(JSONB, nullable=False, default=list,
                         server_default=text("'[]'::jsonb"))
    context_refs = Column(JSONB, nullable=False, default=list,
                          server_default=text("'[]'::jsonb"))
    status = Column(String(16), nullable=False, default="pending", index=True)
    delivered_at = Column(DateTime(timezone=True), nullable=True)
    read_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    finished_at = Column(DateTime(timezone=True), nullable=True)
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))
    # 放在最后：同名的 SQLAlchemy text() 在本类体内会被这个名字遮蔽。
    text = Column(Text, nullable=False, default="")

    __table_args__ = (
        UniqueConstraint("task_id", "request_id", name="uq_pa_task_input_request"),
    )


class PaTaskReport(Base):
    """Build worker/适配层提交的结构化 TaskReport。"""

    __tablename__ = "pa_task_report"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    task_id = Column(
        UUID(as_uuid=True),
        ForeignKey("pa_task.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    run_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    state = Column(String(16), nullable=False, default="progress")
    summary = Column(Text, nullable=False, default="")
    evidence = Column(JSONB, nullable=False, default=dict,
                      server_default=text("'{}'::jsonb"))
    attention_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    usage = Column(JSONB, nullable=False, default=dict,
                   server_default=text("'{}'::jsonb"))
    next_action = Column(Text, nullable=True)
    source = Column(String(32), nullable=False, default="worker")
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class PaAttention(Base):
    """统一注意力台账：Build 审批/提问与任务级等待共用同一张表。"""

    __tablename__ = "pa_attention"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    task_id = Column(
        UUID(as_uuid=True),
        ForeignKey("pa_task.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    workspace_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_workspace.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    session_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_session.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind = Column(String(32), nullable=False, index=True)
    human_action = Column(Text, nullable=False, default="")
    details = Column(JSONB, nullable=False, default=dict,
                     server_default=text("'{}'::jsonb"))
    options = Column(JSONB, nullable=False, default=list,
                     server_default=text("'[]'::jsonb"))
    status = Column(String(16), nullable=False, default="pending", index=True)
    reply_to = Column(String(255), nullable=True, index=True)
    response = Column(JSONB, nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    answered_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PaProjectState(Base):
    """项目（BuildWorkspace）级 PA 状态投影；由 pa_project_log 重放得到。"""

    __tablename__ = "pa_project_state"

    workspace_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_workspace.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True, index=True
    )
    revision = Column(Integer, nullable=False, default=1, server_default=text("1"))
    state = Column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    updated_by = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )


class PaProjectLog(Base):
    """项目级 append-only 日志：checkpoint/笔记/决策/约束/确认/回顾等的唯一事实源。"""

    __tablename__ = "pa_project_log"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    workspace_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_workspace.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True, index=True
    )
    session_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_session.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    run_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_run.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    task_id = Column(
        UUID(as_uuid=True),
        ForeignKey("pa_task.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    kind = Column(String(32), nullable=False, default="checkpoint", index=True)
    status = Column(String(16), nullable=False, default="applied", index=True)
    summary = Column(Text, nullable=True)
    payload = Column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    source = Column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    actor = Column(String(32), nullable=False, default="system")
    target_log_id = Column(BigInteger, nullable=True, index=True)
    dedupe_key = Column(String(255), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "dedupe_key", name="uq_pa_project_log_workspace_dedupe"
        ),
        Index("ix_pa_project_log_workspace_created", "workspace_id", "created_at"),
    )


class PaProjectUnderstanding(Base):
    """项目理解簇派生投影：由 PaProjectLog 的 understanding 事件归约重建，可由日志完整还原。"""

    __tablename__ = "pa_project_understanding"
    __table_args__ = (
        Index(
            "ix_pa_project_understanding_workspace_status",
            "workspace_id",
            "status",
        ),
        Index(
            "ix_pa_project_understanding_workspace_kind",
            "workspace_id",
            "kind",
        ),
        Index(
            "ix_pa_project_understanding_workspace_stale",
            "workspace_id",
            "stale_at",
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_workspace.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_log_id = Column(
        BigInteger,
        ForeignKey("pa_project_log.id", ondelete="SET NULL"),
        nullable=True,
    )
    kind = Column(String(24), nullable=False)
    text = Column(Text, nullable=False, default="")
    scope = Column(JSONB, nullable=False, default=dict, server_default=sa_text("'{}'::jsonb"))
    evidence = Column(JSONB, nullable=False, default=list, server_default=sa_text("'[]'::jsonb"))
    depends_on = Column(JSONB, nullable=False, default=list, server_default=sa_text("'[]'::jsonb"))
    status = Column(String(16), nullable=False, default="candidate", server_default="candidate")
    verification = Column(String(16), nullable=False, default="inferred", server_default="inferred")
    origin = Column(String(16), nullable=False, default="manual", server_default="manual")
    model_meta = Column(JSONB, nullable=True)
    created_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    confirmed_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    superseded_by = Column(UUID(as_uuid=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    last_verified_at = Column(DateTime(timezone=True), nullable=True)
    valid_from = Column(DateTime(timezone=True), nullable=True)
    invalid_at = Column(DateTime(timezone=True), nullable=True)
    stale_at = Column(DateTime(timezone=True), nullable=True)
    stale_reason = Column(Text, nullable=True)


class PaProjectJob(Base):
    """PA 项目同步/摘要/回顾的持久任务队列。"""

    __tablename__ = "pa_project_job"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_workspace.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    session_id = Column(
        UUID(as_uuid=True),
        ForeignKey("build_session.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True, index=True
    )
    kind = Column(String(32), nullable=False, default="checkpoint", index=True)
    dedupe_key = Column(String(255), nullable=False)
    payload = Column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    status = Column(String(16), nullable=False, default="pending", index=True)
    attempts = Column(Integer, nullable=False, default=0, server_default=text("0"))
    max_attempts = Column(Integer, nullable=False, default=3, server_default=text("3"))
    available_at = Column(DateTime(timezone=True), server_default=func.now())
    locked_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "dedupe_key", name="uq_pa_project_job_workspace_dedupe"
        ),
        Index("ix_pa_project_job_status_available", "status", "available_at"),
    )


class PaEvidence(Base):
    """append-only 证据：只存引用/摘要/hash，敏感原文不入库。"""

    __tablename__ = "pa_evidence"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    task_id = Column(
        UUID(as_uuid=True),
        ForeignKey("pa_task.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    run_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    kind = Column(String(32), nullable=False, default="note")
    ref = Column(String(1024), nullable=True)
    hash = Column(String(64), nullable=True)
    summary = Column(Text, nullable=True)
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class PaNotification(Base):
    """通知 outbox：按 dedupe_key 幂等，注意力解决后可撤回/过期。"""

    __tablename__ = "pa_notification"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    task_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    attention_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    kind = Column(String(32), nullable=False, default="attention")
    dedupe_key = Column(String(255), nullable=False, unique=True, index=True)
    status = Column(String(16), nullable=False, default="pending", index=True)
    title = Column(String(200), nullable=False, default="")
    body = Column(Text, nullable=False, default="")
    payload = Column(JSONB, nullable=False, default=dict,
                     server_default=text("'{}'::jsonb"))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    sent_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PaPromptVersion(Base):
    """不可变提示词版本（scope=default 或 team:<name>）；更新/回滚都追加新版本。"""

    __tablename__ = "pa_prompt_version"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    scope = Column(String(120), nullable=False, default="default", index=True)
    version = Column(Integer, nullable=False, default=1)
    base_revision = Column(Integer, nullable=True)
    content = Column(JSONB, nullable=False, default=dict,
                     server_default=text("'{}'::jsonb"))
    note = Column(String(200), nullable=False, default="")
    is_default = Column(Boolean, nullable=False, default=False,
                        server_default=text("false"))
    created_by = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("scope", "version", name="uq_pa_prompt_scope_version"),
    )


class AmySoulVersion(Base):
    """Amy 系统级 SOUL 的不可变版本；更新/回滚都追加新版本。"""

    __tablename__ = "amy_soul_version"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    version = Column(String(32), nullable=False, unique=True)
    revision = Column(Integer, nullable=False, unique=True)
    content = Column(Text, nullable=False)
    sha256 = Column(String(64), nullable=False)
    note = Column(String(200), nullable=False, default="")
    is_active = Column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_by = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class PaEffect(Base):
    """PA 持久副作用/outbox：dedupe key 幂等、退避重试、失败不静默丢。"""

    __tablename__ = "pa_effect"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    task_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    kind = Column(String(32), nullable=False, default="effect")
    dedupe_key = Column(String(255), nullable=False, unique=True, index=True)
    payload = Column(JSONB, nullable=False, default=dict,
                     server_default=text("'{}'::jsonb"))
    status = Column(String(16), nullable=False, default="pending", index=True)
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    max_attempts = Column(Integer, nullable=False, default=3, server_default="3")
    available_at = Column(DateTime(timezone=True), server_default=func.now())
    last_error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    finished_at = Column(DateTime(timezone=True), nullable=True)


class PaSource(Base):
    """主动信息来源（v1：本地文件/定时测试 Source）。"""

    __tablename__ = "pa_source"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind = Column(String(32), nullable=False, default="file")
    title = Column(String(200), nullable=False, default="")
    config = Column(JSONB, nullable=False, default=dict,
                    server_default=text("'{}'::jsonb"))
    status = Column(String(16), nullable=False, default="ready", index=True)
    health = Column(JSONB, nullable=False, default=dict,
                    server_default=text("'{}'::jsonb"))
    cursor = Column(JSONB, nullable=False, default=dict,
                    server_default=text("'{}'::jsonb"))
    last_polled_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PaTrigger(Base):
    """稳定 id 的 Trigger；重复回放幂等，状态观察/派发/驳回/停止留痕。"""

    __tablename__ = "pa_trigger"

    id = Column(String(255), primary_key=True)
    source_id = Column(
        UUID(as_uuid=True),
        ForeignKey("pa_source.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind = Column(String(32), nullable=False, default="file")
    title = Column(String(255), nullable=False, default="")
    actor = Column(String(120), nullable=False, default="source")
    refs = Column(JSONB, nullable=False, default=list,
                  server_default=text("'[]'::jsonb"))
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))
    cursor = Column(String(255), nullable=True)
    status = Column(String(16), nullable=False, default="new", index=True)
    policy_version = Column(Integer, nullable=True)
    task_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    processed_at = Column(DateTime(timezone=True), nullable=True)
    # 放最后：避免遮蔽本类体内前面用的 sqlalchemy.text()。
    text = Column(Text, nullable=False, default="")


class PaPolicy(Base):
    """主动策略版本：allowed/rules/accept_mode（observe|auto）。"""

    __tablename__ = "pa_policy"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version = Column(Integer, nullable=False, default=1)
    allowed = Column(JSONB, nullable=False, default=dict,
                     server_default=text("'{}'::jsonb"))
    rules = Column(JSONB, nullable=False, default=list,
                   server_default=text("'[]'::jsonb"))
    accept_mode = Column(String(16), nullable=False, default="observe")
    active = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    note = Column(String(200), nullable=False, default="")
    created_by = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "version", name="uq_pa_policy_user_version"),
    )


class PluginAudit(Base):
    """插件/配置变更审计。高风险动作必须能回放是谁、改了什么、结果如何。"""

    __tablename__ = "plugin_audit"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True, index=True
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True, index=True
    )
    profile = Column(String(64), nullable=False, default="")
    action = Column(String(64), nullable=False, default="")
    target = Column(String(255), nullable=False, default="")
    status = Column(String(16), nullable=False, default="ok")
    detail = Column(JSONB, nullable=False, default=dict,
                    server_default=text("'{}'::jsonb"))
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class ProfileSnapshot(Base):
    """dsh profile 的可回滚快照：五个控制文件 + 校验和。"""

    __tablename__ = "profile_snapshot"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    profile = Column(String(64), nullable=False, index=True)
    label = Column(String(120), nullable=False, default="")
    path = Column(String(1024), nullable=False)
    files = Column(JSONB, nullable=False, default=dict,
                   server_default=text("'{}'::jsonb"))
    created_by = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))


class Device(Base):
    """统一设备身份：移动端/桌面端/运行时宿主设备的密钥与吊销事实。"""

    __tablename__ = "device"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name = Column(String(120), nullable=False, default="")
    kind = Column(String(24), nullable=False, default="desktop",
                  server_default="desktop")
    public_key = Column(Text, nullable=True)
    key_version = Column(Integer, nullable=False, default=0, server_default="0")
    status = Column(String(16), nullable=False, default="active",
                    server_default="active", index=True)
    trust_level = Column(String(16), nullable=False, default="trusted",
                         server_default="trusted")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    last_seen_at = Column(DateTime(timezone=True), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))


class CapabilityGrant(Base):
    """短期委托能力令牌账本：jti 可吊销，带 act 委托链/受众/scope/acl_epoch。"""

    __tablename__ = "capability_grant"
    __table_args__ = (
        Index("ix_capability_grant_user_exp", "user_id", "expires_at"),
        Index("ix_capability_grant_device", "device_id", "revoked_at"),
    )

    jti = Column(String(64), primary_key=True)
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True, index=True
    )
    device_id = Column(
        UUID(as_uuid=True),
        ForeignKey("device.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    workspace_id = Column(UUID(as_uuid=True), nullable=True)
    session_id = Column(String(128), nullable=True, index=True)
    parent_jti = Column(String(64), nullable=True, index=True)
    audience = Column(String(128), nullable=False)
    scopes = Column(JSONB, nullable=False, default=list,
                    server_default=text("'[]'::jsonb"))
    act = Column(JSONB, nullable=False, default=list,
                 server_default=text("'[]'::jsonb"))
    acl_epoch = Column(Integer, nullable=False, default=0, server_default="0")
    user_token_version = Column(Integer, nullable=False, default=0,
                                server_default="0")
    device_key_version = Column(Integer, nullable=True)
    issued_at = Column(DateTime(timezone=True), server_default=func.now())
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revoke_reason = Column(String(200), nullable=True)
    created_by = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))


class OfflineAuthzPack(Base):
    """签名离线授权包账本：绑定个人租户/设备/scope/ACL epoch/TTL，可吊销。"""

    __tablename__ = "offline_authz_pack"
    __table_args__ = (
        Index("ix_offline_pack_user_exp", "user_id", "expires_at"),
        Index("ix_offline_pack_tenant", "tenant_id", "revoked_at"),
    )

    jti = Column(String(64), primary_key=True)
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    device_id = Column(
        UUID(as_uuid=True),
        ForeignKey("device.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    scopes = Column(JSONB, nullable=False, default=list,
                    server_default=text("'[]'::jsonb"))
    acl_epoch = Column(Integer, nullable=False, default=0, server_default="0")
    user_token_version = Column(Integer, nullable=False, default=0,
                                server_default="0")
    device_key_version = Column(Integer, nullable=True)
    issued_at = Column(DateTime(timezone=True), server_default=func.now())
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revoke_reason = Column(String(200), nullable=True)
    created_by = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))


class OfflineDocument(Base):
    """离线可编辑内容：个人租户内的字段级 LWW 内容与胜出操作版本。"""

    __tablename__ = "offline_document"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    owner_user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title = Column(String(200), nullable=False, default="", server_default="")
    body = Column(Text, nullable=False, default="", server_default="")
    tags = Column(JSONB, nullable=False, default=list,
                  server_default=text("'[]'::jsonb"))
    revisions = Column(JSONB, nullable=False, default=dict,
                       server_default=text("'{}'::jsonb"))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))


class OfflineOperation(Base):
    """离线操作日志：幂等 op_id、接受/冲突隔离/拒绝事实与冲突处理记录。"""

    __tablename__ = "offline_operation"
    __table_args__ = (
        UniqueConstraint("tenant_id", "op_id", name="uq_offline_op_tenant_op"),
        Index("ix_offline_op_tenant_doc", "tenant_id", "doc_id"),
        Index("ix_offline_op_tenant_status", "tenant_id", "status"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    op_id = Column(String(64), nullable=False)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    doc_id = Column(UUID(as_uuid=True), nullable=False)
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    device_id = Column(UUID(as_uuid=True), nullable=True)
    pack_jti = Column(String(64), nullable=True, index=True)
    replica_id = Column(String(64), nullable=False, default="web")
    kind = Column(String(16), nullable=False, default="set")
    field = Column(String(16), nullable=True)
    value = Column(JSONB, nullable=True)
    base_op_id = Column(String(64), nullable=True)
    clock = Column(BigInteger, nullable=True)
    client_at = Column(DateTime(timezone=True), nullable=True)
    received_at = Column(DateTime(timezone=True), server_default=func.now())
    status = Column(String(16), nullable=False, default="accepted")
    reason = Column(String(200), nullable=True)
    conflict = Column(JSONB, nullable=True)
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    resolution = Column(String(16), nullable=True)


class TenantKey(Base):
    """租户根密钥版本（信封加密保存）；空间密钥由根密钥经 HKDF 派生。"""

    __tablename__ = "tenant_key"

    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), primary_key=True
    )
    version = Column(Integer, primary_key=True, default=1)
    wrapped_key = Column(Text, nullable=False)
    status = Column(String(16), nullable=False, default="active",
                    server_default="active")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    retired_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))


class ShareContract(Base):
    """跨租户显式共享合同：owner 租户发起、grantee 租户接受后生效，可撤销/过期/轮换密钥。"""

    __tablename__ = "share_contract"
    __table_args__ = (
        Index("ix_share_contract_owner_status", "owner_tenant_id", "status"),
        Index("ix_share_contract_grantee_status", "grantee_tenant_id", "status"),
        Index("ix_share_contract_resource", "resource_type", "resource_id"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    owner_tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    grantee_tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    resource_type = Column(String(32), nullable=False, default="database")
    resource_id = Column(String(128), nullable=False)
    mode = Column(String(24), nullable=False, default="trusted_local_node")
    scopes = Column(JSONB, nullable=False, default=list,
                    server_default=text("'[]'::jsonb"))
    status = Column(String(16), nullable=False, default="pending",
                    server_default="pending")
    key_version = Column(Integer, nullable=False, default=1, server_default="1")
    expires_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    accepted_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    accepted_at = Column(DateTime(timezone=True), nullable=True)
    rejected_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    rejected_at = Column(DateTime(timezone=True), nullable=True)
    revoked_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revoke_reason = Column(String(500), nullable=False, default="", server_default="")
    ciphertext = Column(Text, nullable=True)
    ciphertext_sha256 = Column(String(64), nullable=True)
    ciphertext_version = Column(Integer, nullable=False, default=0, server_default="0")
    ciphertext_updated_at = Column(DateTime(timezone=True), nullable=True)
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class ShareContractKey(Base):
    """跨租户共享合同的密钥包裹版本：可信本地节点服务端包裹；e2ee 仅存客户端不透明密文。"""

    __tablename__ = "share_contract_key"

    contract_id = Column(
        UUID(as_uuid=True),
        ForeignKey("share_contract.id", ondelete="CASCADE"),
        primary_key=True,
    )
    version = Column(Integer, primary_key=True)
    wrapped_key = Column(Text, nullable=False)
    wrap_scheme = Column(String(32), nullable=False, default="tenant_key_wrap")
    recipient_tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False
    )
    recipient_key_version = Column(Integer, nullable=True)
    created_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revoke_reason = Column(String(200), nullable=True)
    meta = Column(JSONB, nullable=False, default=dict,
                  server_default=text("'{}'::jsonb"))


class ShareContractNote(Base):
    """共享合同协作批注：project/agent_task 生效合同内两侧成员的受控批注与决议。"""

    __tablename__ = "share_contract_note"
    __table_args__ = (
        Index("ix_share_contract_note_contract_status", "contract_id", "status"),
        Index("ix_share_contract_note_contract_created", "contract_id", "created_at"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    contract_id = Column(
        UUID(as_uuid=True),
        ForeignKey("share_contract.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    author_tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    author_user_id = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    author_side = Column(String(8), nullable=False)
    kind = Column(String(16), nullable=False, default="comment")
    body = Column(Text, nullable=False, default="")
    status = Column(String(16), nullable=False, default="open", server_default="open")
    resolved_by = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ShareContractProposal(Base):
    """共享合同协作提案：接收方通过 write scope 提交项目条目，提供方管理员决议后落入项目日志。"""

    __tablename__ = "share_contract_proposal"
    __table_args__ = (
        Index("ix_share_contract_proposal_contract_status", "contract_id", "status"),
        Index("ix_share_contract_proposal_contract_created", "contract_id", "created_at"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    contract_id = Column(
        UUID(as_uuid=True),
        ForeignKey("share_contract.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    author_tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    author_user_id = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    kind = Column(String(24), nullable=False, default="note")
    text = Column(Text, nullable=False, default="")
    status = Column(String(16), nullable=False, default="open", server_default="open")
    resolved_by = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    applied_log_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ShareContractDispute(Base):
    """共享合同争议：project/agent_task 生效合同内任一侧成员发起，另一方陈述/举证，提供方管理员裁决或发起方管理员撤回。"""

    __tablename__ = "share_contract_dispute"
    __table_args__ = (
        Index("ix_share_contract_dispute_contract_status", "contract_id", "status"),
        Index("ix_share_contract_dispute_contract_created", "contract_id", "created_at"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    contract_id = Column(
        UUID(as_uuid=True),
        ForeignKey("share_contract.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    opened_by_tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    opened_by_user_id = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    opened_by_side = Column(String(8), nullable=False)
    kind = Column(String(24), nullable=False, default="other")
    body = Column(Text, nullable=False, default="")
    requested_remedy = Column(Text, nullable=False, default="", server_default="")
    status = Column(String(16), nullable=False, default="open", server_default="open")
    resolution = Column(String(16), nullable=True)
    resolution_note = Column(Text, nullable=True)
    resolved_by = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    withdrawn_by = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    withdrawn_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ShareContractDisputeEntry(Base):
    """争议内 append-only 陈述/举证条目；不保存作者身份以外的新事实源。"""

    __tablename__ = "share_contract_dispute_entry"
    __table_args__ = (
        Index(
            "ix_share_contract_dispute_entry_dispute_created",
            "dispute_id",
            "created_at",
        ),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    dispute_id = Column(
        UUID(as_uuid=True),
        ForeignKey("share_contract_dispute.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    author_tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    author_user_id = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    author_side = Column(String(8), nullable=False)
    kind = Column(String(16), nullable=False, default="statement")
    body = Column(Text, nullable=False, default="")
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class A2aAgentPublication(Base):
    """Agent 公网 A2A 名片发布：显式 opt-in，每个个人租户每 agent 最多一条，public_id 为公开别名。"""

    __tablename__ = "a2a_agent_publication"
    __table_args__ = (
        UniqueConstraint("tenant_id", "agent_id", name="uq_a2a_publication_tenant_agent"),
        Index("ix_a2a_publication_enabled", "enabled"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    agent_id = Column(String(32), nullable=False)
    public_id = Column(String(32), nullable=False, unique=True, index=True)
    enabled = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    allow_requests = Column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class A2aInboundRequest(Base):
    """公网 A2A 入站请求收件箱：外部请求只进入待主人审阅队列，不自动执行、不暴露个人数据。"""

    __tablename__ = "a2a_inbound_request"
    __table_args__ = (
        UniqueConstraint(
            "publication_id",
            "client_message_id",
            name="uq_a2a_inbound_request_publication_client_msg",
        ),
        Index("ix_a2a_inbound_request_tenant_status", "tenant_id", "status"),
        Index("ix_a2a_inbound_request_publication_created", "publication_id", "created_at"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    publication_id = Column(
        UUID(as_uuid=True),
        ForeignKey("a2a_agent_publication.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    public_id = Column(String(32), nullable=False, index=True)
    agent_id = Column(String(32), nullable=False)
    client_message_id = Column(String(160), nullable=True)
    sender_label = Column(String(80), nullable=False, default="", server_default="")
    text = Column(Text, nullable=False, default="")
    status = Column(String(16), nullable=False, default="pending", server_default="pending")
    decision_note = Column(Text, nullable=False, default="", server_default="")
    decided_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    decided_at = Column(DateTime(timezone=True), nullable=True)
    pa_task_id = Column(
        UUID(as_uuid=True),
        ForeignKey("pa_task.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    dispatched_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    dispatched_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class A2aOutboundTarget(Base):
    """公网 A2A 出站目标：主人显式登记并 pin 远端 Agent Card 指纹（HTTPS + allowlist）。"""

    __tablename__ = "a2a_outbound_target"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "card_url", name="uq_a2a_outbound_target_tenant_card"
        ),
        Index("ix_a2a_outbound_target_tenant_status", "tenant_id", "status"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    name = Column(String(200), nullable=False, default="", server_default="")
    card_url = Column(String(1024), nullable=False)
    endpoint_url = Column(String(1024), nullable=False)
    card_sha256 = Column(String(64), nullable=False)
    card_snapshot = Column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    status = Column(String(16), nullable=False, default="active", server_default="active")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class A2aOutboundRequest(Base):
    """公网 A2A 出站消息记录：主人显式发送，远端响应仅作不可信裁剪展示。"""

    __tablename__ = "a2a_outbound_request"
    __table_args__ = (
        UniqueConstraint(
            "target_id",
            "client_message_id",
            name="uq_a2a_outbound_request_target_msg",
        ),
        Index("ix_a2a_outbound_request_tenant_created", "tenant_id", "created_at"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    target_id = Column(
        UUID(as_uuid=True),
        ForeignKey("a2a_outbound_target.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    client_message_id = Column(String(80), nullable=False)
    text = Column(Text, nullable=False, default="")
    status = Column(String(16), nullable=False, default="sent", server_default="sent")
    remote_task_id = Column(String(128), nullable=True)
    remote_state = Column(String(32), nullable=True)
    response_text = Column(Text, nullable=False, default="", server_default="")
    error = Column(Text, nullable=False, default="", server_default="")
    untrusted = Column(
        Boolean, nullable=False, default=True, server_default=sa_text("true")
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    sent_at = Column(DateTime(timezone=True), nullable=True)
    checked_at = Column(DateTime(timezone=True), nullable=True)


class E2eeDeviceKey(Base):
    """E2EE 设备公钥登记表：只存公钥 JWK，服务端不持有私钥、不解密记忆。"""

    __tablename__ = "e2ee_device_key"
    __table_args__ = (
        Index("ix_e2ee_device_key_tenant_user", "tenant_id", "user_id"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    label = Column(String(120), nullable=False, default="")
    algorithm = Column(String(32), nullable=False, default="ECDH-P256")
    public_key_jwk = Column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    status = Column(String(16), nullable=False, default="active", server_default="active")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    revoked_at = Column(DateTime(timezone=True), nullable=True)


class E2eeKeyWrap(Base):
    """设备包裹的保险库密钥（服务端只存不透明密文包裹，无法解包）。"""

    __tablename__ = "e2ee_key_wrap"
    __table_args__ = (
        UniqueConstraint(
            "device_key_id", "key_version", name="uq_e2ee_key_wrap_device_version"
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    device_key_id = Column(
        UUID(as_uuid=True),
        ForeignKey("e2ee_device_key.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    key_version = Column(Integer, nullable=False, default=1)
    algorithm = Column(
        String(64), nullable=False, default="ECDH-P256+HKDF-SHA256+A256GCM"
    )
    wrapped_key = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class E2eeMemoryItem(Base):
    """E2EE 记忆保险库条目：服务端只存客户端 AES-GCM 密文/墓碑，不解析明文。"""

    __tablename__ = "e2ee_memory_item"
    __table_args__ = (
        UniqueConstraint("tenant_id", "item_id", name="uq_e2ee_memory_item_tenant_item"),
        Index("ix_e2ee_memory_item_tenant_user_seq", "tenant_id", "user_id", "seq"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    item_id = Column(String(64), nullable=False)
    seq = Column(
        BigInteger,
        Sequence("e2ee_memory_item_seq"),
        nullable=False,
        unique=True,
        index=True,
    )
    key_version = Column(Integer, nullable=False, default=1)
    alg = Column(String(32), nullable=False, default="AES-256-GCM")
    nonce = Column(String(128), nullable=False, default="")
    ciphertext = Column(Text, nullable=False, default="")
    deleted = Column(Boolean, nullable=False, default=False, server_default=sa_text("false"))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class MobileDevice(Base):
    """移动端配对设备：桌面一次性配对码换取的不透明令牌，只存 SHA-256 哈希。"""

    __tablename__ = "mobile_device"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    device_id = Column(
        UUID(as_uuid=True),
        ForeignKey("device.id", ondelete="CASCADE"),
        nullable=True,
        unique=True,
        index=True,
    )
    name = Column(String(80), nullable=False, default="")
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    token_version = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    last_seen_at = Column(DateTime(timezone=True), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)


class MobilePushSubscription(Base):
    """设备的 Web Push 订阅端点；注销/撤销设备时级联删除。"""

    __tablename__ = "mobile_push_subscription"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    device_id = Column(
        UUID(as_uuid=True),
        ForeignKey("mobile_device.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    endpoint = Column(String(1024), nullable=False)
    p256dh = Column(String(255), nullable=False)
    auth = Column(String(255), nullable=False)
    locale = Column(String(8), nullable=False, default="zh-CN")
    disabled_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(String(200), nullable=False, default="")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "device_id", "endpoint", name="uq_mobile_push_device_endpoint"
        ),
    )


class MobilePushToken(Base):
    """Amy (Expo) 等原生客户端的推送 token；按 (provider, token) 唯一，撤销设备级联删除。"""

    __tablename__ = "mobile_push_token"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    device_id = Column(
        UUID(as_uuid=True),
        ForeignKey("mobile_device.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    provider = Column(String(16), nullable=False, default="expo")
    token = Column(String(255), nullable=False)
    platform = Column(String(16), nullable=False, default="")
    locale = Column(String(8), nullable=False, default="zh-CN")
    disabled_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(String(200), nullable=False, default="")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "provider", "token", name="uq_mobile_push_token_provider_token"
        ),
    )


class MobilePushDelivery(Base):
    """通知 × 推送目标（Web Push 订阅或原生 token）的投递记录：唯一约束防重、attempts/退避/失败可见。"""

    __tablename__ = "mobile_push_delivery"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    notification_id = Column(
        UUID(as_uuid=True),
        ForeignKey("pa_notification.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    device_id = Column(
        UUID(as_uuid=True),
        ForeignKey("mobile_device.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    subscription_id = Column(
        UUID(as_uuid=True),
        ForeignKey("mobile_push_subscription.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    token_id = Column(
        UUID(as_uuid=True),
        ForeignKey("mobile_push_token.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    status = Column(String(16), nullable=False, default="pending")
    attempts = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(String(200), nullable=False, default="")
    sent_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint(
            "notification_id",
            "subscription_id",
            name="uq_mobile_push_delivery_notification_sub",
        ),
        Index(
            "uq_mobile_push_delivery_notification_token",
            "notification_id",
            "token_id",
            unique=True,
            postgresql_where=text("token_id IS NOT NULL"),
        ),
        CheckConstraint(
            "(subscription_id IS NOT NULL) <> (token_id IS NOT NULL)",
            name="ck_mobile_push_delivery_one_target",
        ),
    )


class PaTaskTemplate(Base):
    """用户自定义 PA 任务模板：仅在派发时快照写入任务 meta，不约束历史任务。"""

    __tablename__ = "pa_task_template"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id = Column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True, index=True
    )
    name = Column(String(120), nullable=False)
    instructions = Column(Text, nullable=False, default="")
    acceptance = Column(JSONB, nullable=False, default=list,
                        server_default=text("'[]'::jsonb"))
    default_dispatch_mode = Column(
        String(24), nullable=False, default="auto", server_default="auto"
    )
    deliverable_preset = Column(String(32), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_pa_task_template_user_name"),
    )


class PersonalCharterVersion(Base):
    """个人宪章不可变版本：个人实例自己的规范层，与全局 Amy SOUL 分离。"""

    __tablename__ = "personal_charter_version"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id = Column(
        Integer, ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False, index=True
    )
    revision = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    sha256 = Column(String(64), nullable=False)
    policy = Column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    note = Column(String(200), nullable=False, default="", server_default="")
    is_active = Column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_by = Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("tenant_id", "revision", name="uq_personal_charter_tenant_revision"),
        Index(
            "uq_personal_charter_active_tenant",
            "tenant_id",
            unique=True,
            postgresql_where=text("is_active"),
        ),
    )
