"""从 dsh 安装目录生成完整保留原生能力的 preset 覆盖层。

dsh 的 ``standard`` / ``cordis`` preset 把全部原生工具声明在 ``preset-*`` 行的
``config.plugins`` 里。Loader patch 对 ``config`` 是整块替换，所以这里读取已安装
preset 的原始 YAML，完整保留所有插件，只做两件接入层的事：

1. 把 Ametrine 的只读技能目录追加进 ``skill-filesystem.customSkillDirs``；
2. 去掉 ``tool-plugin-manager`` / ``tool-plugin-market`` 的 ``disabled`` 条件，
   让 Build 会话拿到 dsh 原生插件管理与插件市场工具（不删任何 dsh 工具）。

找不到 preset 或预期结构时直接报错（fail-closed），不生成悄悄缺失能力的 overlay。
不 fork dsh，也不修改安装目录。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

FORCE_ENABLED_PLUGIN_ROW_IDS = {"tool-plugin-manager", "tool-plugin-market"}


def preset_patch_path(runtime_dir: Path, preset: str) -> Path:
    return (
        runtime_dir
        / "node_modules"
        / "@deepseek-ai"
        / "dsh-sdk-preset"
        / "presets"
        / f"{preset}.patch.yml"
    )


def _entry_id(entry: list[str]) -> str | None:
    first = entry[0].strip()
    if not first.startswith("- id:"):
        return None
    return first.split("id:", 1)[1].strip()


def preset_block(
    runtime_dir: Path,
    preset: str,
    *,
    extra_skill_dirs: Iterable[Path | str] = (),
) -> str:
    source = preset_patch_path(runtime_dir, preset)
    if not source.exists():
        raise RuntimeError(f"找不到 dsh preset 定义：{source}")

    lines = source.read_text(encoding="utf-8").splitlines()
    marker = f"- id: preset-{preset}"
    start = next(
        (index for index, line in enumerate(lines) if line.strip() == marker),
        None,
    )
    if start is None:
        raise RuntimeError(f"preset 定义里没有 {marker}：{source}")

    row_indent = len(lines[start]) - len(lines[start].lstrip())
    row = [line[row_indent:] if len(line) >= row_indent else line for line in lines[start:]]

    plugins_index = next(
        (index for index, line in enumerate(row) if line.strip() == "plugins:"),
        None,
    )
    if plugins_index is None:
        raise RuntimeError(f"preset {preset} 没有 plugins 列表：{source}")
    plugins_indent = len(row[plugins_index]) - len(row[plugins_index].lstrip())

    entries: list[list[str]] = []
    current: list[str] | None = None
    child_indent: int | None = None
    for line in row[plugins_index + 1 :]:
        if not line.strip():
            if current is not None:
                current.append(line)
            continue
        indent = len(line) - len(line.lstrip())
        if indent <= plugins_indent:
            break
        if child_indent is None:
            child_indent = indent
        if indent == child_indent and line.strip().startswith("- "):
            if current is not None:
                entries.append(current)
            current = [line]
        elif current is not None:
            current.append(line)
    if current is not None:
        entries.append(current)

    kept: list[list[str]] = []
    for entry in entries:
        entry_id = _entry_id(entry)
        if entry_id in FORCE_ENABLED_PLUGIN_ROW_IDS:
            entry = [line for line in entry if not line.strip().startswith("disabled:")]
        kept.append(entry)

    result = row[: plugins_index + 1]
    for entry in kept:
        result.extend(entry)
    extra = [str(path) for path in extra_skill_dirs if str(path)]
    if extra:
        skill_index = next(
            (i for i, line in enumerate(result) if line.strip() == "customSkillDirs:"),
            None,
        )
        if skill_index is None:
            raise RuntimeError(f"preset {preset} 没有 customSkillDirs：无法注入资产技能目录")
        header = result[skill_index]
        indent = len(header) - len(header.lstrip()) + 2
        injected = [f'{" " * indent}- {json.dumps(path)}' for path in extra]
        result[skill_index + 1 : skill_index + 1] = injected
    return "\n".join(result)
