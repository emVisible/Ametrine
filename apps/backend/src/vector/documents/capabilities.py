"""解析能力矩阵：逐扩展名暴露当前部署真实可用的解析器与缺失依赖。"""

from __future__ import annotations

import importlib.util
import shutil

from .loader import LOADER_MAPPING

# import 模块 → 面向部署者的发布名/动作（与 scripts/doctor.py 口径保持一致）
_DISPLAY = {
    "bs4": "beautifulsoup4",
    "docx": "python-docx",
    "msoffcrypto": "msoffcrypto-tool",
    "odf": "odfpy",
    "pptx": "python-pptx",
    "pypandoc": "pypandoc",
    "unstructured_inference": "unstructured-inference>=1.6.10",
}
_PARSERS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    ".txt": ((), ()),
    ".md": ((), ()),
    ".markdown": ((), ()),
    ".csv": (("unstructured.partition.csv",), ()),
    ".html": (("unstructured.partition.html", "bs4", "lxml"), ()),
    ".eml": (("unstructured.partition.email",), ()),
    ".docx": (("unstructured.partition.docx", "docx"), ()),
    ".pptx": (("unstructured.partition.pptx", "pptx"), ()),
    ".xlsx": (("unstructured.partition.xlsx", "openpyxl", "msoffcrypto"), ()),
    ".odt": (("unstructured.partition.odt", "odf", "pypandoc"), ("pandoc",)),
    ".epub": (("unstructured.partition.epub", "ebooklib", "pypandoc"), ("pandoc",)),
    ".pdf": (
        (
            "unstructured.partition.pdf",
            "unstructured_inference.inference.pdf_image",
            "layoutparser",
            "onnxruntime",
        ),
        (),
    ),
    ".doc": (("unstructured.partition.doc",), ("soffice",)),
    ".ppt": (("unstructured.partition.ppt",), ("soffice",)),
}


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:  # noqa: BLE001
        return False


def _display(name: str) -> str:
    if name.startswith("unstructured.partition."):
        return f"unstructured[{name.rsplit('.', 1)[-1]}]"
    if name.startswith("unstructured_inference"):
        return "unstructured-inference>=1.6.10"
    return _DISPLAY.get(name.split(".")[0], name.split(".")[0])


def parser_capabilities() -> dict:
    items = []
    for ext in sorted(LOADER_MAPPING):
        mods, exes = _PARSERS.get(ext, ((), ()))
        missing = [_display(m) for m in mods if not _has_module(m)]
        missing += [f"{exe}（可执行文件）" for exe in exes if not shutil.which(exe)]
        hint = ""
        if missing:
            hint = "缺少解析依赖：" + "、".join(missing)
            if "soffice" in " ".join(missing):
                hint += "；旧版 Office 可先转成 .docx/.pptx"
            elif "pandoc" in " ".join(missing):
                hint += "；可先导出成 .md/.txt"
        items.append(
            {
                "extension": ext,
                "available": not missing,
                "missing": missing,
                "hint": hint,
            }
        )
    return {
        "supported": sorted(LOADER_MAPPING),
        "available": [item["extension"] for item in items if item["available"]],
        "unavailable": [item["extension"] for item in items if not item["available"]],
        "parsers": items,
    }
