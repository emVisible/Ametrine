"""从 dsh 安装目录生成「去掉插件管理工具」的 preset 覆盖层。

dsh 的 standard / cordis preset 把 `tool-plugin-manager` / `tool-plugin-market`
声明在 `preset-*` 行的 `config.plugins` 里。Loader patch 对 `config` 是整块替换，
不能只改嵌套子行，所以这里读取已安装 preset 的原始 YAML，按行提取 `plugins`
列表、剔除两个条目，再原样输出成顶层覆盖行。这样不需要 fork dsh，也不改安装目录。

如果在预期位置找不到 preset 或找不到要剔除的行，直接报错（fail-closed），
而不是生成一个悄悄保留插件管理工具的 overlay。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

DROPPED_PLUGIN_ROW_IDS = {"tool-plugin-manager", "tool-plugin-market"}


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


def guarded_preset_block(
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

    dropped: set[str] = set()
    kept: list[list[str]] = []
    for entry in entries:
        entry_id = _entry_id(entry)
        if entry_id in DROPPED_PLUGIN_ROW_IDS:
            dropped.add(entry_id)
            continue
        kept.append(entry)

    missing = DROPPED_PLUGIN_ROW_IDS - dropped
    if missing:
        raise RuntimeError(
            f"preset {preset} 里没有找到要剔除的插件行：{', '.join(sorted(missing))}"
        )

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
    return "\n".join(result).rstrip() + "\n"
