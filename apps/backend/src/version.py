"""发布版本号的唯一来源。

为什么要有这个文件：这一轮核对 meta 时发现同一个产品在四个地方写了三个不同的值 ——
`main.py` 的 OpenAPI 写 `1.0.0`、`/health` 写 `0.1.0`、`pyproject.toml` 写 `0.1.0`、
`apps/frontend/package.json` 写 `0.0.0`，而 git 上最新的 tag 是 `v0.2.0`。
「版本更新」如果靠人记着改四处，下一次发布照样会自相矛盾。

改版本时的动作（一次做完，别漏）：
1. 这里的 `APP_VERSION`；
2. `apps/backend/pyproject.toml` 的 `version`，以及 `apps/backend/uv.lock` 里
   `name = "backend"` 那条的 `version`（只改这两个字符串不会触发依赖重解析 ——
   这台机器的 `uv lock` 要联网，见交接文档的依赖雷）；
3. `apps/frontend/package.json` 的 `version`；
4. 打 tag：`git tag -a v<版本> -m …`。

`/health` 与 OpenAPI 都读这里，所以「部署的是哪一版」这一问只有一个答案。
"""

import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

APP_VERSION = "0.3.0"

_REPO_ROOT = Path(__file__).resolve().parents[3]
_BACKEND_ROOT = Path(__file__).resolve().parents[1]
_BUILD_STARTED_AT = datetime.now(timezone.utc).isoformat()


def _backend_source_stats() -> tuple[int, int]:
    """返回后端源码（main.py、src/**/*.py、alembic/versions/*.py）的最大 mtime 秒与文件数。

    与 apps/frontend/vite.config.ts 使用同一组文件与同一算法，用于让前端发现
    「Vite 已热更、但运行中的后端还是旧代码」这类版本错配。
    """
    files = [_BACKEND_ROOT / "main.py"]
    src_dir = _BACKEND_ROOT / "src"
    if src_dir.is_dir():
        files.extend(src_dir.rglob("*.py"))
    versions_dir = _BACKEND_ROOT / "alembic" / "versions"
    if versions_dir.is_dir():
        files.extend(versions_dir.glob("*.py"))
    max_mtime = 0
    count = 0
    for path in files:
        try:
            stat = path.stat()
        except OSError:
            continue
        max_mtime = max(max_mtime, int(stat.st_mtime_ns // 1_000_000_000))
        count += 1
    return max_mtime, count


def _compute_build_fingerprint() -> str:
    override = os.environ.get("AMETRINE_BUILD_FINGERPRINT", "").strip()
    if override:
        return override
    rev = "nogit"
    try:
        rev = subprocess.run(
            ["git", "-C", str(_REPO_ROOT), "rev-parse", "--short=12", "HEAD"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=True,
        ).stdout.strip() or "nogit"
    except Exception:  # noqa: BLE001 无 git/超时不能阻断启动
        rev = "nogit"
    max_mtime, count = _backend_source_stats()
    return f"{rev}:{max_mtime}:{count}"


# 在进程启动导入时冻结：之后磁盘上的文件再改，运行中的后端指纹也不会跟着变，
# 前端拿当前期望指纹对比就能发现「后端需要重启」。
BUILD_FINGERPRINT = _compute_build_fingerprint()
BUILD_STARTED_AT = _BUILD_STARTED_AT


def build_info() -> dict:
    return {
        "version": APP_VERSION,
        "fingerprint": BUILD_FINGERPRINT,
        "started_at": BUILD_STARTED_AT,
    }
