"""S1-T4: Git 凭据加密存储、broker 能力校验、helper 与真实 clone/fetch/push。"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import subprocess
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.build import controller as build_controller
from src.build import dsh as dsh_module, git_broker, lock
from src.build.gateway import GatewayGrant
from src.config import postgre_addr
from src.inference import crypto
from src.models import (Base, BuildGitCredential, BuildSession,
                        BuildWorkspace, PluginAudit, Role, User)


def _caps(*, git_enabled: bool = True, hosts: list[str] | None = None) -> dict:
    return {
        "network": {
            "mode": "allowlist",
            "hosts": list(hosts if hosts is not None else ["github.com"]),
        },
        "extra_read_roots": [],
        "git": {"enabled": git_enabled, "provider": "github", "scopes": ["repo"]},
        "write": True,
    }


def test_authorize_git_access_requires_git_capability_and_allowlist():
    host = git_broker.authorize_git_access(
        _caps(), protocol="https", host="GitHub.com"
    )
    assert host == "github.com"

    with pytest.raises(HTTPException) as exc:
        git_broker.authorize_git_access(_caps(git_enabled=False), protocol="https", host="github.com")
    assert exc.value.status_code == 403

    with pytest.raises(HTTPException) as exc:
        git_broker.authorize_git_access(
            _caps(hosts=["registry.npmjs.org"]), protocol="https", host="github.com"
        )
    assert exc.value.status_code == 403

    with pytest.raises(HTTPException) as exc:
        git_broker.authorize_git_access(_caps(), protocol="ftp", host="github.com")
    assert exc.value.status_code == 403

    # 显式端口与 wildcard 走同一套匹配
    assert git_broker.authorize_git_access(
        _caps(hosts=["localhost:8443"]), protocol="https", host="localhost:8443"
    ) == "localhost:8443"
    assert git_broker.authorize_git_access(
        _caps(hosts=["*.github.com:443"]), protocol="https", host="api.github.com"
    ) == "api.github.com"

    # full 联网允许已保存的 GitHub 凭据；off 仍拒绝
    full = {
        "network": {"mode": "full", "hosts": []},
        "extra_read_roots": [],
        "git": {"enabled": True, "provider": "github", "scopes": ["repo"]},
        "write": True,
    }
    assert git_broker.authorize_git_access(full, protocol="https", host="github.com") == "github.com"
    off = {**full, "network": {"mode": "off", "hosts": []}}
    with pytest.raises(HTTPException) as exc:
        git_broker.authorize_git_access(off, protocol="https", host="github.com")
    assert exc.value.status_code == 403


def test_helper_script_and_runtime_env_contain_no_secret(monkeypatch, tmp_path):
    monkeypatch.setattr(lock, "user_build_home", lambda uid: tmp_path / "home" / f"u{uid}")
    monkeypatch.setattr(lock, "user_tmp", lambda uid: tmp_path / "tmp" / f"u{uid}")
    monkeypatch.setattr(lock, "user_dsh_home", lambda uid: tmp_path / "dsh" / f"u{uid}")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_envleak_should_never_appear")
    grant = GatewayGrant(token="grant-short-lived", user_id=7, tenant_id=1, session_id="s1")
    env = dsh_module.EngineSupervisor()._runtime_env(grant, None, None)
    build_home = tmp_path / "home" / "u7"
    helper = git_broker.helper_path(build_home)
    config = git_broker.git_config_path(build_home)
    assert helper.exists() and os.access(helper, os.X_OK)
    assert env["GIT_CONFIG_GLOBAL"] == str(config)
    assert env["AMETRINE_GIT_BROKER_URL"].endswith("/api/build/git/credential")
    assert env["AMETRINE_BUILD_TOKEN"] == "grant-short-lived"
    blob = (
        json.dumps(env)
        + helper.read_text(encoding="utf-8")
        + config.read_text(encoding="utf-8")
    )
    assert "ghp_envleak_should_never_appear" not in blob
    assert "AMETRINE_GIT_BROKER_URL" in helper.read_text(encoding="utf-8")
    config_text = config.read_text(encoding="utf-8")
    assert "insteadOf = git@github.com:" in config_text
    assert "insteadOf = ssh://git@github.com/" in config_text


class _StubBroker:
    def __init__(self, token: str, pat: str, allowed_host: str) -> None:
        self.token = token
        self.pat = pat
        self.allowed_host = allowed_host
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    payload = json.loads(raw or b"{}")
                except Exception:
                    payload = {}
                auth = self.headers.get("Authorization") or ""
                outer.requests.append(
                    {
                        "path": self.path,
                        "auth": auth,
                        "payload": payload,
                        "raw": raw.decode("utf-8", "replace"),
                    }
                )
                if auth != f"Bearer {outer.token}":
                    self._json(401, {"detail": "bad token"})
                    return
                host = str(payload.get("host") or "")
                if host != outer.allowed_host:
                    self._json(403, {"detail": "host not allowed"})
                    return
                self._json(200, {"username": "x-access-token", "password": outer.pat})

            def _json(self, status: int, body: dict):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/api/build/git/credential"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _run_helper(build_home: Path, broker_url: str, token: str, host: str) -> subprocess.CompletedProcess:
    helper = git_broker.helper_path(build_home)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(build_home),
        "AMETRINE_BUILD_TOKEN": token,
        "AMETRINE_GIT_BROKER_URL": broker_url,
    }
    return subprocess.run(
        [str(helper), "get"],
        input=f"protocol=https\nhost={host}\n\n",
        text=True,
        capture_output=True,
        env=env,
        timeout=20,
    )


def test_helper_exchanges_session_token_for_credential(tmp_path):
    pat = "ghp_helper_test_secret_9876"
    broker = _StubBroker("grant-token", pat, "github.com")
    build_home = tmp_path / "home"
    git_broker.ensure_git_helper(build_home)
    try:
        ok = _run_helper(build_home, broker.url, "grant-token", "github.com")
        assert ok.returncode == 0
        assert "username=x-access-token" in ok.stdout
        assert f"password={pat}" in ok.stdout
        assert broker.requests[-1]["auth"] == "Bearer grant-token"
        assert pat not in broker.requests[-1]["raw"]
        assert pat not in broker.requests[-1]["auth"]

        # 域名不被允许：helper 安静退出，不输出任何凭据
        denied = _run_helper(build_home, broker.url, "grant-token", "gitlab.com")
        assert denied.returncode == 0
        assert denied.stdout.strip() == ""
        assert pat not in denied.stdout
        assert pat not in denied.stderr
    finally:
        broker.close()


class _GitHttpServer:
    """用真实 git http-backend + Basic auth 模拟本地 Git HTTP 上游。"""

    def __init__(self, project_root: Path, expected_auth: str) -> None:
        self.project_root = project_root
        self.expected_auth = expected_auth
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                return

            def _auth_ok(self) -> bool:
                return (self.headers.get("Authorization") or "") == outer.expected_auth

            def _serve(self):
                if not self._auth_ok():
                    body = b"authentication required"
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="ametrine-test"')
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                parsed = urlsplit(self.path)
                env = {
                    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                    "GIT_PROJECT_ROOT": str(outer.project_root),
                    "GIT_HTTP_EXPORT_ALL": "1",
                    "REQUEST_METHOD": self.command,
                    "PATH_INFO": parsed.path,
                    "QUERY_STRING": parsed.query,
                    "CONTENT_TYPE": self.headers.get("Content-Type") or "",
                    "CONTENT_LENGTH": str(len(body)),
                    "REMOTE_ADDR": "127.0.0.1",
                    "GIT_CONFIG_NOSYSTEM": "1",
                }
                proto = self.headers.get("Git-Protocol")
                if proto:
                    env["HTTP_GIT_PROTOCOL"] = proto
                    env["GIT_PROTOCOL"] = proto
                proc = subprocess.run(
                    ["git", "http-backend"],
                    env=env,
                    input=body,
                    capture_output=True,
                    timeout=30,
                )
                raw = proc.stdout
                sep = b"\r\n\r\n" if b"\r\n\r\n" in raw else b"\n\n"
                if sep not in raw:
                    self.send_response(500)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                head, payload = raw.split(sep, 1)
                status = 200
                out_headers: list[tuple[str, str]] = []
                for line in head.decode("iso-8859-1", "replace").splitlines():
                    if ":" not in line:
                        continue
                    key, value = line.split(":", 1)
                    key = key.strip()
                    value = value.strip()
                    if key.lower() == "status":
                        status = int(value.split(" ", 1)[0])
                    elif key.lower() != "content-length":
                        out_headers.append((key, value))
                self.send_response(status)
                for key, value in out_headers:
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(payload)

            do_GET = _serve
            do_POST = _serve

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _git(*args: str, cwd: Path | None = None, env: dict | None = None, input: bytes | None = None):
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        env=env,
        input=input,
        capture_output=True,
        timeout=40,
    )


def test_real_git_clone_fetch_push_with_helper_and_no_token_leak(tmp_path):
    if not shutil.which("git"):
        pytest.skip("缺少 git")
    pat = "ghp_e2e_secret_token_4321"
    token = "grant-e2e-token"
    root = tmp_path / "gitroot"
    root.mkdir()
    bare = root / "repo.git"
    seed = tmp_path / "seed"
    assert _git("init", "--bare", "-b", "main", str(bare)).returncode == 0
    assert _git("init", "-b", "main", str(seed)).returncode == 0
    _git("config", "user.email", "test@example.com", cwd=seed)
    _git("config", "user.name", "Test", cwd=seed)
    (seed / "README.md").write_text("# seed\n", encoding="utf-8")
    assert _git("add", "README.md", cwd=seed).returncode == 0
    assert _git("commit", "-m", "seed", cwd=seed).returncode == 0
    assert _git("push", str(bare), "main:main", cwd=seed).returncode == 0
    _git("--git-dir", str(bare), "config", "http.receivepack", "true")

    expected_auth = "Basic " + base64.b64encode(
        f"x-access-token:{pat}".encode()
    ).decode()
    git_server = _GitHttpServer(root, expected_auth)
    broker = _StubBroker(token, pat, f"127.0.0.1:{git_server.port}")
    build_home = tmp_path / "buildhome"
    helper = git_broker.ensure_git_helper(build_home)
    assert pat not in helper.read_text(encoding="utf-8")
    assert pat not in git_broker.git_config_path(build_home).read_text(encoding="utf-8")
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(build_home),
        "TMPDIR": str(tmp_path),
        "GIT_CONFIG_GLOBAL": str(git_broker.git_config_path(build_home)),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "AMETRINE_BUILD_TOKEN": token,
        "AMETRINE_GIT_BROKER_URL": broker.url,
    }
    url = f"http://127.0.0.1:{git_server.port}/repo.git"
    clone = tmp_path / "clone"
    try:
        cloned = _git("clone", url, str(clone), env=env)
        assert cloned.returncode == 0, cloned.stderr.decode("utf-8", "replace")
        assert (clone / "README.md").read_text(encoding="utf-8") == "# seed\n"
        outputs = [cloned.stdout.decode("utf-8", "replace"), cloned.stderr.decode("utf-8", "replace")]

        _git("config", "user.email", "test@example.com", cwd=clone)
        _git("config", "user.name", "Test", cwd=clone)
        (clone / "new.txt").write_text("from clone\n", encoding="utf-8")
        assert _git("add", "new.txt", cwd=clone).returncode == 0
        assert _git("commit", "-m", "from clone", cwd=clone).returncode == 0
        pushed = _git("push", "origin", "main", cwd=clone, env=env)
        assert pushed.returncode == 0, pushed.stderr.decode("utf-8", "replace")
        outputs += [pushed.stdout.decode("utf-8", "replace"), pushed.stderr.decode("utf-8", "replace")]

        log = _git("--git-dir", str(bare), "log", "--oneline", "-1", "main")
        assert b"from clone" in log.stdout

        # 另一个提交从 seed 推到 bare 的新分支，再用 HTTP fetch 取回
        (seed / "second.txt").write_text("second\n", encoding="utf-8")
        _git("add", "second.txt", cwd=seed)
        _git("commit", "-m", "second", cwd=seed)
        seed_head = _git("rev-parse", "HEAD", cwd=seed).stdout.strip()
        assert _git("push", str(bare), "HEAD:refs/heads/extra", cwd=seed).returncode == 0
        fetched = _git("fetch", "origin", "extra", cwd=clone, env=env)
        assert fetched.returncode == 0, fetched.stderr.decode("utf-8", "replace")
        outputs += [fetched.stdout.decode("utf-8", "replace"), fetched.stderr.decode("utf-8", "replace")]
        origin_extra = _git("rev-parse", "origin/extra", cwd=clone).stdout.strip()
        assert origin_extra == seed_head

        # 所有可扫描的载体都不含明文 token
        assert pat not in json.dumps(env)
        assert pat not in "".join(outputs)
        assert all(pat not in str(r) for r in broker.requests)
        assert all(r["auth"] == f"Bearer {token}" for r in broker.requests)
        assert broker.requests and broker.requests[0]["payload"]["host"] == f"127.0.0.1:{git_server.port}"
    finally:
        broker.close()
        git_server.close()


def test_credentials_encrypted_broker_enforces_capabilities_and_audits(monkeypatch):
    import src.activity.service as activity_service  # noqa: PLC0415

    async def _noop_record(**kwargs):
        return None

    monkeypatch.setattr(activity_service, "record", _noop_record)
    monkeypatch.setenv("PROVIDER_KEY_ENCRYPTION_KEY", crypto.generate_key())

    schema = f"test_build_git_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin_engine = create_async_engine(base, poolclass=None)
    engine = create_async_engine(
        base,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def run():
        async with admin_engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            async with engine.begin() as conn:
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
                await conn.run_sync(
                    lambda sync_conn: Base.metadata.create_all(
                        sync_conn, checkfirst=False
                    )
                )
            async with session_factory() as db:
                db.add(Role(id=1, name="user"))
                await db.flush()
                user = User(
                    name=f"u-{uuid.uuid4().hex[:6]}",
                    password="x",
                    role_id=1,
                    is_active=True,
                    token_version=0,
                )
                other = User(
                    name=f"u-{uuid.uuid4().hex[:6]}",
                    password="x",
                    role_id=1,
                    is_active=True,
                    token_version=0,
                )
                db.add_all([user, other])
                await db.flush()
                workspace = BuildWorkspace(
                    user_id=user.id,
                    name="Repo",
                    path="/tmp/repo",
                    root_path="/tmp/repo",
                    slug="repo",
                    capabilities=_caps(),
                )
                db.add(workspace)
                await db.flush()
                session = BuildSession(
                    workspace_id=workspace.id, user_id=user.id, title="s"
                )
                db.add(session)
                await db.commit()
                await db.refresh(workspace)
                await db.refresh(session)

                pat = "ghp_db_secret_token_5566"
                assert await git_broker.list_credentials(db, user) == []
                created = await git_broker.set_credential(
                    db, user, host="github.com", token=pat
                )
                assert created["credential_hint"] == "…5566"
                assert "token" not in created and "password" not in created
                stored = await db.get(BuildGitCredential, created["id"])
                assert stored is not None
                assert stored.credential_ciphertext is not None
                assert pat.encode() not in bytes(stored.credential_ciphertext)
                listed = await git_broker.list_credentials(db, user)
                assert listed and listed[0]["host"] == "github.com"
                assert pat not in json.dumps(listed)

                issued = await git_broker.broker_credential(
                    db,
                    user,
                    session_id=str(session.id),
                    protocol="https",
                    host="github.com",
                    path="me/repo.git",
                )
                assert issued["password"] == pat
                assert issued["username"] == "x-access-token"

                # 换域名失败
                with pytest.raises(HTTPException) as exc:
                    await git_broker.broker_credential(
                        db,
                        user,
                        session_id=str(session.id),
                        protocol="https",
                        host="gitlab.com",
                    )
                assert exc.value.status_code == 403

                # 关闭 git capability 立即失败（即使凭据仍存在）
                disabled_caps = _caps(git_enabled=False)
                workspace.capabilities = disabled_caps
                await db.commit()
                with pytest.raises(HTTPException) as exc:
                    await git_broker.broker_credential(
                        db,
                        user,
                        session_id=str(session.id),
                        protocol="https",
                        host="github.com",
                    )
                assert exc.value.status_code == 403

                # 开启 git 但域名不在 allowlist 也失败
                workspace.capabilities = _caps(hosts=["registry.npmjs.org"])
                await db.commit()
                with pytest.raises(HTTPException) as exc:
                    await git_broker.broker_credential(
                        db,
                        user,
                        session_id=str(session.id),
                        protocol="https",
                        host="github.com",
                    )
                assert exc.value.status_code == 403

                # 审计行存在且不含明文 token
                audits = (
                    await db.execute(
                        select(PluginAudit)
                        .where(PluginAudit.profile == "build-git")
                        .order_by(PluginAudit.id)
                    )
                ).scalars().all()
                actions = [row.action for row in audits]
                assert "git_credential_set" in actions
                assert "git_credential_used" in actions
                assert "git_credential_denied" in actions
                audit_blob = json.dumps(
                    [row.detail for row in audits], ensure_ascii=False
                )
                assert pat not in audit_blob

                # 其他用户不能删/改别人的凭据
                with pytest.raises(HTTPException) as exc:
                    await git_broker.delete_credential(db, other, created["id"])
                assert exc.value.status_code == 404

                # 删除凭据后 broker 返回 404
                workspace.capabilities = _caps()
                await db.commit()
                deleted = await git_broker.delete_credential(db, user, created["id"])
                assert deleted["deleted"] is True
                with pytest.raises(HTTPException) as exc:
                    await git_broker.broker_credential(
                        db,
                        user,
                        session_id=str(session.id),
                        protocol="https",
                        host="github.com",
                    )
                assert exc.value.status_code == 404
        finally:
            await engine.dispose()
            async with admin_engine.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin_engine.dispose()

    asyncio.run(run())


def test_git_credential_routes_registered_and_broker_rejects_bad_token():
    from main import app  # noqa: PLC0415

    paths = app.openapi()["paths"]
    assert "get" in paths["/api/build/git-credentials"]
    assert "put" in paths["/api/build/git-credentials"]
    assert "delete" in paths["/api/build/git-credentials/{credential_id}"]
    assert "post" in paths["/api/build/git/credential"]

    request = SimpleNamespace(headers={"authorization": "Bearer nope"})

    async def run():
        await build_controller.build_git_credential_broker(
            build_controller.GitCredentialBrokerIn(
                protocol="https", host="github.com", path=""
            ),
            request,
            relation_db=None,
        )

    with pytest.raises(HTTPException) as exc:
        asyncio.run(run())
    assert exc.value.status_code == 401
