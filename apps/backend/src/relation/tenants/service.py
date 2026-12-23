from fastapi import Depends, HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from src.client import get_relation_db
from src.models import (
    Collection,
    Database,
    Tenant,
    TenantMember,
    TenantRole,
    User,
    UserDatabasePermission,
)
from ..databases.service import DatabaseService, get_database_service
from src.authz_policy import (
    BUILTIN_ROLE_CAPABILITIES,
    CAP_MEMBERS_MANAGE,
    classification_rank,
    load_tenant_actor,
    normalize_capabilities,
    normalize_classification,
    policy_engine,
    tenant_has_capability,
)
from src.user.quota import is_unlimited, usage_by_user

_UNSET = object()


class TenantService:
    def __init__(self, relation_db: AsyncSession, database_service: DatabaseService):
        self.relation_db = relation_db
        self.database = database_service

    async def _bump_acl_epoch(self, tenant_id: int) -> None:
        await self.relation_db.execute(
            update(Tenant)
            .where(Tenant.id == int(tenant_id))
            .values(acl_epoch=func.coalesce(Tenant.acl_epoch, 0) + 1)
        )

    async def visible_tenant_ids(self, viewer: User | None) -> set[int] | None:
        """查看者可见的租户；None = 平台管理员全量。"""
        if viewer is None:
            return None
        from src.user.auth.service import is_admin  # noqa: PLC0415

        if is_admin(viewer):
            return None
        ids = set(
            (
                await self.relation_db.execute(
                    select(TenantMember.tenant_id).where(
                        TenantMember.user_id == viewer.id
                    )
                )
            ).scalars().all()
        )
        if viewer.personal_tenant_id is not None:
            ids.add(int(viewer.personal_tenant_id))
        return {int(i) for i in ids}

    async def _is_tenant_manager(self, user_id: int, tenant_id: int) -> bool:
        return await tenant_has_capability(
            self.relation_db, user_id, tenant_id, CAP_MEMBERS_MANAGE
        )

    async def get_all_tenants(self, viewer: User | None = None):
        # 原来每个租户再查一次 Database 拿名字：租户数一多就是 N+1。
        # tenant.database_id 是外键，直接 join 一次取完。
        visible = await self.visible_tenant_ids(viewer)
        stmt = (
            select(Tenant.id, Tenant.name, Tenant.database_id, Database.name)
            .outerjoin(Database, Database.id == Tenant.database_id)
            .order_by(Tenant.name)
        )
        if visible is not None:
            if not visible:
                return []
            stmt = stmt.where(Tenant.id.in_(visible))
        result = await self.relation_db.execute(stmt)
        counts = await self._member_counts()
        return [
            {
                "id": tenant_id,
                "name": name,
                "database": database_name,
                "member_count": counts.get(tenant_id, 0),
            }
            for tenant_id, name, _db_id, database_name in result.all()
        ]

    async def _member_counts(self) -> dict[int, int]:
        result = await self.relation_db.execute(
            select(TenantMember.tenant_id, func.count())
            .group_by(TenantMember.tenant_id)
        )
        return {row[0]: row[1] for row in result.all()}

    async def get_overview(self):
        """一次请求摊平「租户 × 成员 × 知识库 × 授权」四张表。

        管理台原来的调用形状是：列租户 1 次 + 每展开一个租户再要 1 次成员 +
        每个用户的知识库授权又要 1 次 —— 折叠面板需要同时看到这些数字，
        于是首屏就是 1+N+M 次往返。这里换成固定 7 条分组查询，与数据量无关。
        """
        tenants_rows = await self.relation_db.execute(
            select(Tenant.id, Tenant.name, Tenant.database_id, Database.name)
            .outerjoin(Database, Database.id == Tenant.database_id)
            .order_by(Tenant.name)
        )
        members_rows = await self.relation_db.execute(
            select(
                TenantMember.tenant_id,
                TenantMember.user_id,
                TenantMember.role,
                TenantMember.clearance,
                TenantMember.custom_role_id,
                TenantRole.name,
                TenantRole.permissions,
                TenantMember.created_at,
                User.name,
            )
            .join(User, User.id == TenantMember.user_id)
            .outerjoin(TenantRole, TenantRole.id == TenantMember.custom_role_id)
            .order_by(User.name)
        )
        collections_rows = await self.relation_db.execute(
            select(Collection.database_id, func.count(Collection.id)).group_by(
                Collection.database_id
            )
        )
        databases_rows = await self.relation_db.execute(
            select(Database.id, Database.name, Database.description, Database.is_active)
            .order_by(Database.name)
        )
        grants_rows = await self.relation_db.execute(
            select(
                UserDatabasePermission.user_id,
                UserDatabasePermission.database_id,
                UserDatabasePermission.can_read,
                UserDatabasePermission.can_write,
                UserDatabasePermission.can_manage,
                Database.name,
            )
            .outerjoin(Database, Database.id == UserDatabasePermission.database_id)
            .order_by(UserDatabasePermission.user_id)
        )
        users_rows = await self.relation_db.execute(
            select(
                User.id,
                User.name,
                User.role_id,
                User.is_active,
                User.email,
                User.last_login_at,
                User.daily_token_limit,
                User.monthly_token_limit,
            ).order_by(User.name)
        )
        # 用量三列原来直接从 `user.*_token_used` 里读，而全仓没有任何地方写它们 ——
        # 于是管理员看到的用量对每个人都恰好是 0，而 `/api/current` 那边是现算的真值。
        # 现在两边共用同一份聚合口径，且整张表只发两条查询（不是每人一条）。
        daily_usage = await usage_by_user(self.relation_db, "day")
        monthly_usage = await usage_by_user(self.relation_db, "month")
        total_usage = await usage_by_user(self.relation_db, "all")

        collection_counts: dict[int, int] = {
            db_id: n for db_id, n in collections_rows.all() if db_id is not None
        }

        # 成员事实只来自 TenantMember（多对多）；不再有 legacy 单租户指针。
        members_by_tenant: dict[int, dict[int, dict]] = {}
        for (
            tenant_id,
            user_id,
            role,
            clearance,
            custom_role_id,
            custom_role_name,
            custom_permissions,
            created_at,
            name,
        ) in members_rows.all():
            members_by_tenant.setdefault(tenant_id, {})[user_id] = {
                "user_id": user_id,
                "name": name,
                "role": role or "member",
                "clearance": clearance or "internal",
                "custom_role_id": custom_role_id,
                "custom_role_name": custom_role_name,
                "capabilities": sorted(
                    policy_engine.capabilities_for(role, custom_permissions)
                ),
                "joined_at": created_at.isoformat() if created_at else None,
                "source": "member",
            }

        tenant_bindings: dict[int, int] = {}
        tenants = []
        for tenant_id, name, database_id, database_name in tenants_rows.all():
            tenant_bindings[tenant_id] = database_id
            members = sorted(
                members_by_tenant.get(tenant_id, {}).values(),
                key=lambda m: m["name"],
            )
            tenants.append(
                {
                    "id": tenant_id,
                    "name": name,
                    "member_count": len(members),
                    "owner_count": sum(
                        1 for m in members if m["role"] in ("owner", "admin")
                    ),
                    "database": (
                        {
                            "id": database_id,
                            "name": database_name,
                            "collection_count": collection_counts.get(database_id, 0),
                        }
                        if database_id
                        else None
                    ),
                    "members": members,
                }
            )

        databases = [
            {
                "id": db_id,
                "name": db_name,
                "description": description,
                "is_active": is_active,
                "collection_count": collection_counts.get(db_id, 0),
                "tenant_id": next(
                    (t for t, d in tenant_bindings.items() if d == db_id), None
                ),
            }
            for db_id, db_name, description, is_active in databases_rows.all()
        ]

        grants = [
            {
                "user_id": user_id,
                "database_id": database_id,
                "database_name": database_name,
                "can_read": can_read,
                "can_write": can_write,
                "can_manage": can_manage,
            }
            for (
                user_id,
                database_id,
                can_read,
                can_write,
                can_manage,
                database_name,
            ) in grants_rows.all()
        ]

        tenant_for_user: dict[int, int] = {}
        for tid, bucket in members_by_tenant.items():
            for uid in bucket:
                tenant_for_user.setdefault(uid, tid)
        users = [
            {
                "id": uid,
                "name": uname,
                "role_id": role_id,
                "is_active": is_active,
                "email": email,
                "tenant_id": tenant_for_user.get(uid),
                "last_login_at": last_login.isoformat() if last_login else None,
                "daily_token_limit": daily_limit,
                "daily_token_used": daily_usage.get(uid, 0),
                "monthly_token_limit": monthly_limit,
                "monthly_token_used": monthly_usage.get(uid, 0),
                "total_token_used": total_usage.get(uid, 0),
                # 与 /api/current 同一份语义：让界面自己判 limit<=0 会长出第二套口径
                # （那边已经这么做了，所以成员页与设置页对「无限制」的说法才会一致）。
                "daily_unlimited": is_unlimited(daily_limit),
                "monthly_unlimited": is_unlimited(monthly_limit),
            }
            for (
                uid,
                uname,
                role_id,
                is_active,
                email,
                last_login,
                daily_limit,
                monthly_limit,
            ) in users_rows.all()
        ]

        member_user_ids = {m["user_id"] for b in members_by_tenant.values() for m in b.values()}
        return {
            "tenants": tenants,
            "databases": databases,
            "grants": grants,
            "users": users,
            "unaffiliated_user_count": sum(1 for u in users if u["id"] not in member_user_ids),
        }

    async def get_tenant_by_id(self, tenant_id: int):
        result = await self.relation_db.execute(
            select(Tenant).where(Tenant.id == tenant_id)
        )
        return result.scalar_one_or_none()

    async def get_tenant_by_name(self, name: str):
        result = await self.relation_db.execute(
            select(Tenant).where(Tenant.name == name)
        )
        return result.scalar_one_or_none()

    async def search_tenants(self, value: str, viewer: User | None = None):
        visible = await self.visible_tenant_ids(viewer)
        stmt = select(Tenant).where(Tenant.name.contains(value))
        if visible is not None:
            if not visible:
                return []
            stmt = stmt.where(Tenant.id.in_(visible))
        result = await self.relation_db.execute(stmt)
        return result.scalars().all()

    async def delete_tenant(self, tenant_id: int):
        tenant = await self.get_tenant_by_id(tenant_id)
        if not tenant:
            raise HTTPException(status_code=404, detail="Tenant not found")
        # 原来返回 message 时引用了已 delete 的对象属性，SQLAlchemy 会在这之后
        # 因为会话过期而拒绝读取；先把名字取出来。
        name = tenant.name
        await self.relation_db.delete(tenant)
        try:
            await self.relation_db.commit()
        except IntegrityError:
            await self.relation_db.rollback()
            raise HTTPException(
                status_code=400, detail="关联数据删除失败，请先清理相关资源"
            )
        return {"message": f"Tenant {name} 已删除"}

    async def create_tenant(self, name: str):
        existing = await self.get_tenant_by_name(name)
        if existing:
            raise HTTPException(status_code=400, detail="Tenant already exists")
        tenant = Tenant(name=name)
        self.relation_db.add(tenant)
        try:
            await self.relation_db.commit()
            await self.relation_db.refresh(tenant)
        except IntegrityError:
            await self.relation_db.rollback()
            raise HTTPException(status_code=400, detail="创建租户失败")
        return tenant

    async def get_members(self, tenant_id: int, viewer: User | None = None):
        if viewer is not None:
            from src.user.auth.service import is_admin  # noqa: PLC0415

            if not is_admin(viewer) and not await self._is_tenant_manager(
                viewer.id, tenant_id
            ):
                raise HTTPException(
                    status_code=403, detail="仅平台管理员或该租户所有者/管理员可查看成员"
                )
        # 成员列表要显示用户名，只返回 user_id 会让前端为每个人再查一次
        result = await self.relation_db.execute(
            select(TenantMember, User.name, TenantRole.name, TenantRole.permissions)
            .join(User, User.id == TenantMember.user_id)
            .outerjoin(TenantRole, TenantRole.id == TenantMember.custom_role_id)
            .where(TenantMember.tenant_id == tenant_id)
            .order_by(User.name)
        )
        return [
            {
                "user_id": m.user_id,
                "name": name,
                "role": m.role,
                "clearance": m.clearance or "internal",
                "custom_role_id": m.custom_role_id,
                "custom_role_name": custom_role_name,
                "capabilities": sorted(
                    policy_engine.capabilities_for(m.role, custom_permissions)
                ),
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m, name, custom_role_name, custom_permissions in result.all()
        ]

    VALID_TENANT_ROLES = frozenset({"owner", "admin", "member"})

    @staticmethod
    def _validated_clearance(value: str | None) -> str:
        try:
            return normalize_classification(value or "internal")
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    async def _validated_custom_role(
        self, tenant_id: int, custom_role_id: int | None
    ) -> int | None:
        if custom_role_id is None:
            return None
        try:
            rid = int(custom_role_id)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="自定义角色 ID 不合法") from exc
        role_row = await self.relation_db.get(TenantRole, rid)
        if role_row is None or int(role_row.tenant_id) != int(tenant_id):
            raise HTTPException(status_code=404, detail="自定义角色不属于该租户")
        return int(role_row.id)

    async def _custom_permissions(self, custom_role_id: int | None) -> tuple[str, ...]:
        if custom_role_id is None:
            return ()
        row = await self.relation_db.get(TenantRole, int(custom_role_id))
        return tuple(row.permissions or ()) if row is not None else ()

    @staticmethod
    def _role_caps(role: str | None, extra) -> frozenset[str]:
        return policy_engine.capabilities_for(role or "member", extra)

    async def _actor_authority(
        self, tenant_id: int, actor: User | None
    ):
        """委派成员的可授上限：平台管理员与内置 owner/admin 不受上限约束（返回 None）。"""
        if actor is None:
            return None
        from src.user.auth.service import is_admin  # noqa: PLC0415

        if is_admin(actor):
            return None
        actor_ctx = await load_tenant_actor(
            self.relation_db, actor.id, int(tenant_id)
        )
        if actor_ctx is None:
            raise HTTPException(status_code=403, detail="不是该租户成员")
        if actor_ctx.role in ("owner", "admin"):
            return None
        return actor_ctx

    async def _enforce_role_grant(
        self,
        tenant_id: int,
        actor: User | None,
        *,
        role: str | None,
        clearance: str | None,
        custom_role_id: int | None,
    ) -> None:
        """非内置管理员不能授予超出自身能力/clearance 的角色或成员许可。"""
        authority = await self._actor_authority(tenant_id, actor)
        if authority is None:
            return
        caps = self._role_caps(
            role, await self._custom_permissions(custom_role_id)
        )
        if not caps <= authority.capabilities:
            raise HTTPException(
                status_code=403, detail="不能授予超出自身能力范围的角色"
            )
        if classification_rank(clearance) > classification_rank(
            authority.clearance
        ):
            raise HTTPException(
                status_code=403, detail="不能授予高于自身 clearance 的许可"
            )

    async def _enforce_member_authority(
        self, tenant_id: int, actor: User | None, member: TenantMember
    ) -> None:
        """非内置管理员不能操作权限/clearance 高于自身的成员。"""
        authority = await self._actor_authority(tenant_id, actor)
        if authority is None:
            return
        caps = self._role_caps(
            member.role, await self._custom_permissions(member.custom_role_id)
        )
        if not caps <= authority.capabilities or classification_rank(
            member.clearance
        ) > classification_rank(authority.clearance):
            raise HTTPException(
                status_code=403, detail="不能操作权限或许可高于自身的成员"
            )

    async def _enforce_role_manage(
        self, tenant_id: int, actor: User | None, permissions
    ) -> None:
        authority = await self._actor_authority(tenant_id, actor)
        if authority is None:
            return
        if not frozenset(permissions or ()) <= authority.capabilities:
            raise HTTPException(
                status_code=403, detail="不能创建或修改超出自身能力范围的角色"
            )

    async def add_member(
        self,
        tenant_id: int,
        user_id: int,
        role: str = "member",
        *,
        clearance: str | None = None,
        custom_role_id: int | None = None,
        actor: User | None = None,
    ):
        tenant = await self.get_tenant_by_id(tenant_id)
        if not tenant:
            raise HTTPException(status_code=404, detail="Tenant not found")
        role = (role or "member").strip().lower()
        if role not in self.VALID_TENANT_ROLES:
            raise HTTPException(status_code=422, detail="租户角色只能是 owner / admin / member")
        user = await self.relation_db.get(User, user_id)
        if not user:
            raise HTTPException(status_code=404, detail="用户不存在")
        if clearance is None and tenant.mode == "personal" and role == "owner":
            clearance_value = "restricted"
        else:
            clearance_value = self._validated_clearance(clearance)
        custom_id = await self._validated_custom_role(tenant_id, custom_role_id)
        await self._enforce_role_grant(
            tenant_id,
            actor,
            role=role,
            clearance=clearance_value,
            custom_role_id=custom_id,
        )

        existing = await self.relation_db.execute(
            select(TenantMember).where(
                TenantMember.user_id == user_id,
                TenantMember.tenant_id == tenant_id,
            )
        )
        if existing.scalar_one_or_none():
            raise HTTPException(status_code=400, detail="用户已在该租户中")

        self.relation_db.add(
            TenantMember(
                user_id=user_id,
                tenant_id=tenant_id,
                role=role,
                clearance=clearance_value,
                custom_role_id=custom_id,
            )
        )
        await self._bump_acl_epoch(tenant_id)
        await self.relation_db.commit()
        return {"message": "已加入租户"}

    async def update_member(
        self,
        tenant_id: int,
        user_id: int,
        *,
        role: str | None = None,
        clearance: str | None = None,
        custom_role_id: int | None | object = _UNSET,
        actor: User | None = None,
    ):
        result = await self.relation_db.execute(
            select(TenantMember).where(
                TenantMember.user_id == user_id,
                TenantMember.tenant_id == tenant_id,
            )
        )
        member = result.scalar_one_or_none()
        if not member:
            raise HTTPException(status_code=404, detail="用户不在此租户中")
        current_role = member.role or "member"
        next_role = current_role
        if role is not None:
            next_role = (role or "").strip().lower()
            if next_role not in self.VALID_TENANT_ROLES:
                raise HTTPException(
                    status_code=422, detail="租户角色只能是 owner / admin / member"
                )
        next_clearance = member.clearance
        if clearance is not None:
            next_clearance = self._validated_clearance(clearance)
        next_custom = member.custom_role_id
        if custom_role_id is not _UNSET:
            next_custom = await self._validated_custom_role(
                tenant_id, custom_role_id  # type: ignore[arg-type]
            )
        # 先校验不可越级授予/操作更高权限成员，再做任何写入。
        await self._enforce_member_authority(tenant_id, actor, member)
        await self._enforce_role_grant(
            tenant_id,
            actor,
            role=next_role,
            clearance=next_clearance,
            custom_role_id=next_custom,
        )
        changed = False
        if current_role == "owner" and next_role != "owner":
            count = await self.relation_db.scalar(
                select(func.count(TenantMember.id)).where(
                    TenantMember.tenant_id == tenant_id,
                    TenantMember.role == "owner",
                )
            )
            if int(count or 0) <= 1:
                raise HTTPException(status_code=400, detail="至少保留一名租户所有者")
        if member.role != next_role:
            member.role = next_role
            changed = True
        if next_clearance is not None and member.clearance != next_clearance:
            member.clearance = next_clearance
            changed = True
        if custom_role_id is not _UNSET and member.custom_role_id != next_custom:
            member.custom_role_id = next_custom
            changed = True
        if changed:
            await self._bump_acl_epoch(tenant_id)
        await self.relation_db.commit()
        return {
            "message": "成员已更新",
            "user_id": user_id,
            "role": member.role,
            "clearance": member.clearance or "internal",
            "custom_role_id": member.custom_role_id,
        }

    # ── 自定义租户角色（能力包） ──────────────────────────────────────
    @staticmethod
    def _role_payload(row: TenantRole) -> dict:
        return {
            "id": row.id,
            "tenant_id": row.tenant_id,
            "name": row.name,
            "builtin": False,
            "permissions": sorted(row.permissions or []),
            "created_by": row.created_by,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }

    async def list_tenant_roles(self, tenant_id: int) -> list[dict]:
        rows = (
            await self.relation_db.execute(
                select(TenantRole)
                .where(TenantRole.tenant_id == tenant_id)
                .order_by(TenantRole.name)
            )
        ).scalars().all()
        out = [
            {
                "id": None,
                "tenant_id": tenant_id,
                "name": name,
                "builtin": True,
                "permissions": sorted(
                    BUILTIN_ROLE_CAPABILITIES.get(name, frozenset())
                ),
            }
            for name in ("owner", "admin", "member")
        ]
        out.extend(self._role_payload(row) for row in rows)
        return out

    @staticmethod
    def _validated_permissions(permissions) -> list[str]:
        try:
            return list(normalize_capabilities(permissions))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    async def create_tenant_role(
        self,
        tenant_id: int,
        name: str,
        permissions,
        *,
        created_by: int | None = None,
        actor: User | None = None,
    ) -> dict:
        tenant = await self.get_tenant_by_id(tenant_id)
        if not tenant:
            raise HTTPException(status_code=404, detail="Tenant not found")
        cleaned = (name or "").strip()
        if not cleaned or len(cleaned) > 64:
            raise HTTPException(status_code=422, detail="角色名需为 1..64 个字符")
        if cleaned.lower() in self.VALID_TENANT_ROLES:
            raise HTTPException(status_code=422, detail="内置角色名不可用作自定义角色")
        perms = self._validated_permissions(permissions)
        await self._enforce_role_manage(tenant_id, actor, perms)
        existing = await self.relation_db.scalar(
            select(TenantRole.id).where(
                TenantRole.tenant_id == tenant_id,
                TenantRole.name == cleaned,
            )
        )
        if existing is not None:
            raise HTTPException(status_code=409, detail="同名自定义角色已存在")
        row = TenantRole(
            tenant_id=tenant_id,
            name=cleaned,
            permissions=perms,
            created_by=created_by,
        )
        self.relation_db.add(row)
        await self.relation_db.commit()
        await self.relation_db.refresh(row)
        return self._role_payload(row)

    async def update_tenant_role(
        self,
        role_id: int,
        *,
        name: str | None = None,
        permissions=None,
        actor: User | None = None,
    ) -> dict:
        row = await self.relation_db.get(TenantRole, int(role_id))
        if row is None:
            raise HTTPException(status_code=404, detail="自定义角色不存在")
        cleaned_name: str | None = None
        if name is not None:
            cleaned_name = name.strip()
            if not cleaned_name or len(cleaned_name) > 64:
                raise HTTPException(status_code=422, detail="角色名需为 1..64 个字符")
            if cleaned_name.lower() in self.VALID_TENANT_ROLES:
                raise HTTPException(status_code=422, detail="内置角色名不可用作自定义角色")
            duplicate = await self.relation_db.scalar(
                select(TenantRole.id).where(
                    TenantRole.tenant_id == row.tenant_id,
                    TenantRole.name == cleaned_name,
                    TenantRole.id != row.id,
                )
            )
            if duplicate is not None:
                raise HTTPException(status_code=409, detail="同名自定义角色已存在")
        next_perms: list[str] | None = None
        if permissions is not None:
            next_perms = self._validated_permissions(permissions)
        await self._enforce_role_manage(row.tenant_id, actor, row.permissions)
        if next_perms is not None:
            await self._enforce_role_manage(row.tenant_id, actor, next_perms)
        if cleaned_name is not None:
            row.name = cleaned_name
        if next_perms is not None:
            row.permissions = next_perms
        await self._bump_acl_epoch(row.tenant_id)
        await self.relation_db.commit()
        await self.relation_db.refresh(row)
        return self._role_payload(row)

    async def delete_tenant_role(
        self, role_id: int, *, actor: User | None = None
    ) -> dict:
        row = await self.relation_db.get(TenantRole, int(role_id))
        if row is None:
            raise HTTPException(status_code=404, detail="自定义角色不存在")
        await self._enforce_role_manage(row.tenant_id, actor, row.permissions)
        assigned = await self.relation_db.scalar(
            select(func.count(TenantMember.id)).where(
                TenantMember.custom_role_id == row.id
            )
        )
        if int(assigned or 0) > 0:
            raise HTTPException(
                status_code=409,
                detail=f"仍有 {int(assigned)} 名成员使用该角色，请先调整成员",
            )
        await self.relation_db.delete(row)
        await self.relation_db.commit()
        return {"message": "自定义角色已删除"}

    async def remove_member(
        self, tenant_id: int, user_id: int, *, actor: User | None = None
    ):
        result = await self.relation_db.execute(
            select(TenantMember).where(
                TenantMember.user_id == user_id,
                TenantMember.tenant_id == tenant_id,
            )
        )
        member = result.scalar_one_or_none()
        if not member:
            raise HTTPException(status_code=404, detail="用户不在此租户中")
        await self._enforce_member_authority(tenant_id, actor, member)
        if member.role == "owner":
            count = await self.relation_db.scalar(
                select(func.count(TenantMember.id)).where(
                    TenantMember.tenant_id == tenant_id,
                    TenantMember.role == "owner",
                )
            )
            if int(count or 0) <= 1:
                raise HTTPException(status_code=400, detail="至少保留一名租户所有者")
        await self.relation_db.delete(member)
        await self._bump_acl_epoch(tenant_id)
        await self.relation_db.commit()
        return {"message": "已移出租户"}


def get_tenant_service(
    relation_db: AsyncSession = Depends(get_relation_db),
    database_service: DatabaseService = Depends(get_database_service),
):
    return TenantService(relation_db=relation_db, database_service=database_service)
