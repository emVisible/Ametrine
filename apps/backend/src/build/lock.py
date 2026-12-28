"""DSH 集成路径与锁文件。版本解析统一走内核层（``src.kernel``）。"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

from src.kernel import service as kernel_service

ROOT = Path(__file__).resolve().parents[4]
LOCK_PATH = ROOT / "config" / "dsh-lock.json"


def load_lock() -> dict[str, Any]:
    return json.loads(LOCK_PATH.read_text(encoding="utf-8"))


_LOCK = load_lock()


def home() -> Path:
    return Path(os.path.expanduser(_LOCK["home"]))


def runtime_dir(version: str | None = None) -> Path:
    resolved = version or kernel_service.active_version()
    return kernel_service.runtime_dir(resolved)


def runtime_bin() -> Path:
    return runtime_dir() / _LOCK["runtime"]["bin"]


def profile_active() -> str:
    return _LOCK["profiles"]["active"]


def profile_dev() -> str:
    return _LOCK["profiles"]["dev"]


def bundle_dir() -> Path:
    return ROOT / "apps" / "dsh-bundle"


def bundle_name() -> str:
    return _LOCK["bundle"]["name"]


def version() -> str:
    return kernel_service.active_version()


def gateway_base() -> str:
    return os.environ.get(
        "AMETRINE_BUILD_GATEWAY_BASE", "http://127.0.0.1:3000/api/build/gateway/v1"
    ).rstrip("/")


def workspaces_root() -> Path:
    root = Path(
        os.path.expanduser(
            os.environ.get("AMETRINE_BUILD_WORKSPACES", "~/.ametrine/build/workspaces")
        )
    )
    root.mkdir(parents=True, exist_ok=True)
    return root


def projects_root() -> Path:
    """托管项目的默认根：新项目按 slug 落在它下面。"""
    root = Path(
        os.path.expanduser(
            os.environ.get(
                "AMETRINE_BUILD_PROJECTS_ROOT", "~/.ametrine/build/projects"
            )
        )
    )
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def project_roots() -> list[Path]:
    """宿主项目根白名单（默认只允许托管项目根与 ~/Self）。

    可用 `AMETRINE_BUILD_PROJECT_ROOTS` 覆盖（用 os.pathsep 分隔，如冒号）。
    白名单本身不挂载；只挂用户显式选定的项目子目录。
    """
    raw = (os.environ.get("AMETRINE_BUILD_PROJECT_ROOTS") or "").strip()
    roots: list[Path] = []
    if raw:
        for part in raw.split(os.pathsep):
            text = part.strip()
            if not text:
                continue
            roots.append(Path(os.path.expanduser(text)).resolve())
    else:
        roots.extend(
            [
                projects_root(),
                Path(os.path.expanduser("~/Self")).resolve(),
            ]
        )
    deduped: list[Path] = []
    for root in roots:
        if root not in deduped:
            deduped.append(root)
    return deduped


def user_projects_root(user_id: int, tenant_id: int | None = None) -> Path:
    """用户托管项目命名空间：有活动租户时按 `u{user}/t{tenant}` 隔离。"""
    base = projects_root() / f"u{int(user_id)}"
    if tenant_id is not None:
        base = base / f"t{int(tenant_id)}"
    base.mkdir(parents=True, exist_ok=True)
    return base.resolve()


def server_shared_roots() -> list[Path]:
    """服务端白名单里可绑定/共享的宿主根（排除自动托管项目根本身）。"""
    managed = projects_root()
    out: list[Path] = []
    for root in project_roots():
        resolved = root.resolve()
        if resolved == managed:
            continue
        if resolved not in out:
            out.append(resolved)
    return out


def allowed_roots_for_user(
    user_id: int,
    *,
    tenant_id: int | None = None,
    tenant_roots: list[str] | None = None,
) -> list[Path]:
    """用户可挂载/引用的项目根：共享根策略 + 自己的（租户）托管命名空间。

    tenant_roots:
      - None = 继承服务端全部共享根（旧行为）；
      - [] = 仅允许自己的托管命名空间；
      - 列表 = 仅这些共享根（调用方已校验在服务端上限内）+ 自己的托管命名空间。
    共享 `projects_root()` 本身不直接作为允许根，只暴露当前用户命名空间。
    """
    own = user_projects_root(user_id, tenant_id)
    out: list[Path] = []
    if tenant_roots is None:
        for root in project_roots():
            candidate = own if root == projects_root() else root
            if candidate not in out:
                out.append(candidate)
    else:
        shared = server_shared_roots()
        for raw in tenant_roots:
            candidate = Path(raw).expanduser().resolve()
            # 策略可能写在环境白名单变更之前：使用时再按当前服务端共享根收紧一次。
            if not any(
                candidate == root or candidate.is_relative_to(root) for root in shared
            ):
                continue
            if candidate not in out:
                out.append(candidate)
    if own not in out:
        out.append(own)
    return out


def describe_project_roots() -> str:
    return "、".join(str(root) for root in project_roots())


def is_foreign_managed_path(raw: str | os.PathLike[str], user_id: int) -> bool:
    """路径落在托管项目根下、但不属于当前用户的命名空间。"""
    try:
        resolved = Path(os.path.expanduser(str(raw))).resolve(strict=False)
        managed = projects_root()
        own = (managed / f"u{int(user_id)}").resolve(strict=False)
    except (OSError, ValueError):
        return True
    return resolved.is_relative_to(managed) and not resolved.is_relative_to(own)


def validate_user_project_root(
    raw: str | os.PathLike[str],
    *,
    user_id: int,
    must_exist: bool = True,
    tenant_id: int | None = None,
    tenant_roots: list[str] | None = None,
) -> Path:
    """用户级项目根校验：允许根内 + 不能进入他人/共享托管命名空间。"""
    resolved = validate_project_root(
        raw,
        must_exist=must_exist,
        roots=allowed_roots_for_user(
            user_id, tenant_id=tenant_id, tenant_roots=tenant_roots
        ),
    )
    if is_foreign_managed_path(resolved, user_id):
        raise ValueError(f"不能使用其他用户或共享托管根下的项目路径：{resolved}")
    return resolved


def validate_project_root(
    raw: str | os.PathLike[str],
    *,
    must_exist: bool = True,
    roots: list[Path] | None = None,
) -> Path:
    """校验项目根：必须绝对、位于白名单内且不能是白名单根本身。"""
    text = str(raw).strip()
    if not text:
        raise ValueError("项目路径不能为空")
    candidate = Path(os.path.expanduser(text))
    if not candidate.is_absolute():
        raise ValueError("项目路径必须是绝对路径（可用 ~ 开头）")
    resolved = candidate.resolve(strict=False)
    if must_exist:
        if not resolved.exists():
            raise ValueError(f"项目路径不存在：{resolved}")
        if not resolved.is_dir():
            raise ValueError(f"项目路径不是目录：{resolved}")
    allowed = [Path(root).expanduser().resolve() for root in (roots if roots is not None else project_roots())]
    described = "、".join(str(root) for root in allowed)
    for root in allowed:
        if resolved == root:
            raise ValueError(
                "不能直接把白名单根目录本身作为项目（只挂选定项目子目录）："
                f"{resolved}。允许根：{described}"
            )
        if resolved.is_relative_to(root):
            return resolved
    raise ValueError(
        f"项目路径不在允许根白名单内：{resolved}。允许根：{described}"
    )


def asset_roots() -> list[Path]:
    """只读资产/技能目录（默认 Stoa 技能目录），不默认挂整个 home。

    `AMETRINE_BUILD_ASSET_ROOTS` 用系统路径分隔符分隔，可同时给目录和
    `AGENTS.md` 文件路径（去重后目录进沙箱只读白名单，文件只读入指令缓冲）。
    """
    raw = (os.environ.get("AMETRINE_BUILD_ASSET_ROOTS") or "").strip()
    items = (
        [part.strip() for part in raw.split(os.pathsep) if part.strip()]
        if raw
        else ["~/Self/Stoa/skills"]
    )
    out: list[Path] = []
    for item in items:
        path = Path(os.path.expanduser(item)).resolve(strict=False)
        if path.is_dir() and path not in out:
            out.append(path)
    return out


def _asset_items() -> list[Path]:
    raw = (os.environ.get("AMETRINE_BUILD_ASSET_ROOTS") or "").strip()
    items = (
        [part.strip() for part in raw.split(os.pathsep) if part.strip()]
        if raw
        else ["~/Self/Stoa/skills"]
    )
    return [Path(os.path.expanduser(item)).resolve(strict=False) for item in items]


def skill_dirs() -> list[Path]:
    """skill-filesystem.customSkillDirs 的扫描根。

    Stoa 的布局是 `<skills>/local/<name>/SKILL.md` 与 `<skills>/community/...`，
    而 dsh 只扫描每个 customSkillDir 的直接子项；因此把 local/community 也展开为根。
    """
    out: list[Path] = []
    for root in asset_roots():
        candidates = [root]
        for sub in ("local", "community"):
            if (root / sub).is_dir():
                candidates.append(root / sub)
        for path in candidates:
            if path not in out:
                out.append(path)
    return out


def asset_agent_files() -> list[Path]:
    out: list[Path] = []
    for item in _asset_items():
        candidates: list[Path] = []
        if item.is_file() and item.name in ("AGENTS.md", "CLAUDE.md"):
            candidates.append(item)
        elif item.is_dir():
            candidates.append(item / "AGENTS.md")
            # 默认 Stoa skills 根旁边有 ~/Self/Stoa/AGENTS.md
            if item.name == "skills" and (item.parent / "AGENTS.md").is_file():
                candidates.append(item.parent / "AGENTS.md")
        for path in candidates:
            if path.is_file() and path not in out:
                out.append(path)
    return out


def sync_user_instructions(user_id: int) -> Path:
    """把配置的只读 AGENTS.md 合并进用户 DSH_HOME/AGENTS.md（dsh 指令插件的用户级入口）。"""
    target = user_dsh_home(user_id) / "AGENTS.md"
    sources = asset_agent_files()
    if not sources:
        return target
    parts: list[str] = []
    for path in sources:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if text.strip():
            parts.append(f"<!-- from {path} -->\n{text.rstrip()}")
    if parts:
        content = "\n\n".join(parts) + "\n"
        if not target.exists() or target.read_text(encoding="utf-8", errors="replace") != content:
            target.write_text(content, encoding="utf-8")
    return target


def build_home_root() -> Path:
    root = Path(
        os.path.expanduser(
            os.environ.get("AMETRINE_BUILD_HOME_ROOT", "~/.ametrine/build/home")
        )
    )
    root.mkdir(parents=True, exist_ok=True)
    return root


def user_build_home(user_id: int) -> Path:
    """每个用户的 build HOME：dsh 子进程的 HOME，不共享 ~/.ssh 或 git 凭据。"""
    path = build_home_root() / f"u{user_id}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def user_tmp(user_id: int) -> Path:
    path = user_build_home(user_id) / "tmp"
    path.mkdir(parents=True, exist_ok=True)
    return path


_SAFE_SEGMENT = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")


def encode_segment(raw: str) -> str:
    """对齐 dsh-session-persistence-jsonl 的 encodeSegment（目录段编码）。"""
    if raw == ".":
        return "~002E"
    if raw == "..":
        return "~002E~002E"
    out: list[str] = []
    for ch in raw:
        if ch != "~" and ch in _SAFE_SEGMENT:
            out.append(ch)
        else:
            out.append(f"~{ord(ch):04X}")
    return "".join(out)


def project_key(cwd: str | os.PathLike[str]) -> str:
    """对齐 dsh 的 projectKey：cwd 映射成 sessions/<key> 目录名。"""
    text = str(cwd)
    if not text:
        raise ValueError("cannot encode an empty project path")
    readable: list[str] = []
    separator_run = False
    for ch in text:
        if ch in "/\\:":
            if not separator_run:
                readable.append("-")
            separator_run = True
        elif ch != "~" and ch in _SAFE_SEGMENT:
            readable.append(ch)
            separator_run = False
        else:
            readable.append(f"~{ord(ch):04X}")
            separator_run = False
    joined = "".join(readable).lstrip("-") or "root"
    return f"--{joined[:251]}--"


def _sync_user_profile(global_dir: Path, user_dir: Path) -> None:
    """把全局已安装 profile 的元数据镜像到每用户目录。

    dsh boot 每次必写 profile 目录下的 `cordis.yml`，所以不能整体 symlink 到只读
    全局目录：元数据用副本（小文件），依赖树 `node_modules` 用指向全局的只读
    链接（沙箱里全局 profile 目录只有读权限）。
    """
    user_dir.mkdir(parents=True, exist_ok=True)
    for entry in global_dir.iterdir():
        name = entry.name
        if name in ("node_modules", ".plugin-manager", "cordis.yml"):
            continue
        dest = user_dir / name
        if entry.is_symlink():
            target = entry.resolve()
            if dest.is_symlink():
                if dest.resolve() == target:
                    continue
                dest.unlink()
            elif dest.exists():
                continue
            dest.symlink_to(target, target_is_directory=target.is_dir())
            continue
        if not entry.is_file():
            continue
        data = entry.read_bytes()
        if dest.is_symlink():
            dest.unlink()
        elif dest.exists():
            if dest.read_bytes() == data:
                continue
        dest.write_bytes(data)
    modules_src = global_dir / "node_modules"
    modules_dest = user_dir / "node_modules"
    if modules_src.exists():
        target = modules_src.resolve()
        if modules_dest.is_symlink():
            if modules_dest.resolve() != target:
                modules_dest.unlink()
                modules_dest.symlink_to(target, target_is_directory=True)
        elif not modules_dest.exists():
            modules_dest.symlink_to(target, target_is_directory=True)
    cordis = user_dir / "cordis.yml"
    if not cordis.exists() and not cordis.is_symlink():
        src_cordis = global_dir / "cordis.yml"
        if src_cordis.exists():
            cordis.write_bytes(src_cordis.read_bytes())
        else:
            cordis.write_text(
                "# dsh profile root — an empty entry list.\n[]\n", encoding="utf-8"
            )


def user_dsh_home(user_id: int) -> Path:
    """每用户 DSH_HOME：sessions/attachments/storages 独立，profiles 镜像全局只读内容。"""
    path = home() / "users" / f"u{user_id}"
    path.mkdir(parents=True, exist_ok=True)
    profiles = path / "profiles"
    if profiles.is_symlink():
        profiles.unlink()
    profiles.mkdir(parents=True, exist_ok=True)
    global_profiles = home() / "profiles"
    if global_profiles.exists():
        for global_profile in global_profiles.iterdir():
            if global_profile.is_dir():
                _sync_user_profile(global_profile, profiles / global_profile.name)
    return path


def _legacy_key_belongs_to_user(key: str, user_id: int) -> bool:
    root_key = project_key(workspaces_root() / f"u{user_id}")
    # root_key 形如 --...-u1--；子工作区 key 是 --...-u1-default--
    prefix = root_key[:-2] + "-"
    return key.startswith(prefix) or key == root_key


def migrate_legacy_sessions(user_id: int) -> int:
    """把旧共享 DSH_HOME 里属于该用户的会话目录搬到每用户 DSH_HOME。

    幂等：旧目录里搬空后删除空 projectKey；目标已存在会话时跳过（不覆盖）。
    """
    old_root = home() / "sessions"
    if not old_root.exists():
        return 0
    new_root = user_dsh_home(user_id) / "sessions"
    moved = 0
    for key_dir in list(old_root.iterdir()):
        if not key_dir.is_dir() or not _legacy_key_belongs_to_user(key_dir.name, user_id):
            continue
        target_key = new_root / key_dir.name
        for session_dir in list(key_dir.iterdir()):
            if not session_dir.is_dir():
                continue
            target = target_key / session_dir.name
            target_key.mkdir(parents=True, exist_ok=True)
            if target.exists():
                continue
            shutil.move(str(session_dir), str(target))
            moved += 1
        try:
            if not any(key_dir.iterdir()):
                key_dir.rmdir()
        except OSError:
            pass
    return moved


def remove_session_logs(user_id: int, session_id: str) -> int:
    """删除 Build 会话对应的 dsh 会话日志（保留工作区文件）。"""
    encoded = encode_segment(str(session_id))
    roots = [user_dsh_home(user_id) / "sessions", home() / "sessions"]
    removed = 0
    for root in roots:
        if not root.exists():
            continue
        for key_dir in list(root.iterdir()):
            if not key_dir.is_dir():
                continue
            if root == roots[1] and not _legacy_key_belongs_to_user(key_dir.name, user_id):
                continue
            for name in {str(session_id), encoded}:
                target = key_dir / name
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
                    removed += 1
        for empty in list(root.iterdir()):
            if empty.is_dir():
                try:
                    if not any(empty.iterdir()):
                        empty.rmdir()
                except OSError:
                    pass
    return removed


def runtimes_root() -> Path:
    root = home() / "runtime"
    root.mkdir(parents=True, exist_ok=True)
    return root


def market_file() -> Path:
    path = home() / "market.json"
    if not path.exists():
        path.write_text('{"indexes": []}\n', encoding="utf-8")
    return path


def snapshots_root() -> Path:
    root = home() / "snapshots"
    root.mkdir(parents=True, exist_ok=True)
    return root


def profile_dir(profile: str) -> Path:
    return home() / "profiles" / profile
