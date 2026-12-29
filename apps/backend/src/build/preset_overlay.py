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


def _set_disabled(entry: list[str]) -> list[str]:
    first = entry[0]
    dash_indent = len(first) - len(first.lstrip())
    prop_indent = dash_indent + 2
    for line in entry[1:]:
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            indent = len(line) - len(line.lstrip())
            if indent > dash_indent:
                prop_indent = indent
                break
    out: list[str] = []
    replaced = False
    for line in entry:
        if line.strip().startswith("disabled:"):
            indent = line[: len(line) - len(line.lstrip())]
            out.append(f"{indent}disabled: true")
            replaced = True
        else:
            out.append(line)
    if not replaced:
        out.insert(1, " " * prop_indent + "disabled: true")
    return out


def _set_prefix(entry: list[str], prefix: str) -> list[str]:
    out: list[str] = []
    replaced = False
    for line in entry:
        if line.strip().startswith("prefix:"):
            indent = line[: len(line) - len(line.lstrip())]
            out.append(f"{indent}prefix: {json.dumps(prefix, ensure_ascii=False)}")
            replaced = True
        else:
            out.append(line)
    if not replaced:
        raise RuntimeError("dsh persona 插件没有 prefix 配置，无法注入 Amy 指令")
    return out


def preset_block(
    runtime_dir: Path,
    preset: str,
    *,
    extra_skill_dirs: Iterable[Path | str] = (),
    disabled_rows: Iterable[str] = (),
    persona_prefix: str | None = None,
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

    disabled_set = {str(row_id) for row_id in disabled_rows if str(row_id)}
    seen_ids: set[str] = set()
    kept: list[list[str]] = []
    for entry in entries:
        entry_id = _entry_id(entry)
        if entry_id:
            seen_ids.add(entry_id)
        if entry_id in FORCE_ENABLED_PLUGIN_ROW_IDS:
            entry = [line for line in entry if not line.strip().startswith("disabled:")]
        if entry_id and entry_id in disabled_set:
            entry = _set_disabled(entry)
        if entry_id == "persona" and persona_prefix is not None:
            entry = _set_prefix(entry, persona_prefix)
        kept.append(entry)
    missing = sorted(disabled_set - seen_ids)
    if missing:
        raise RuntimeError(
            f"政策禁用的 dsh preset 行不存在（fail-closed）：{', '.join(missing)}"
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
    return "\n".join(result)
