from __future__ import annotations

import posixpath
import re
import zipfile
from glob import glob
from html.parser import HTMLParser
from multiprocessing import Pool
from os import cpu_count, path
from typing import List
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from langchain.docstore.document import Document
from langchain_community.document_loaders import (
    CSVLoader,
    TextLoader,
    UnstructuredEmailLoader,
    UnstructuredExcelLoader,
    UnstructuredHTMLLoader,
    UnstructuredPowerPointLoader,
    UnstructuredWordDocumentLoader,
)
from src.client import get_splitter
from src.config import doc_addr
from tqdm import tqdm

# zip 内单条目解压上限：EPUB/ODT 是压缩包，避免异常文件在解析线程里吃光内存。
_MAX_ZIP_ENTRY_BYTES = 32 * 1024 * 1024


class ParserUnavailable(Exception):
    """扩展名在白名单里，但这套部署缺了解析它的依赖。

    区别于「文件类型不接受」（415）和「上游模型服务不可用」（502）：这是部署能力缺口，
    用户没有做错任何事，重装依赖就能修 —— 所以必须给出**装什么**，而不是一个 500。

    不写自定义 __init__：批量入库走 multiprocessing.Pool，异常要能被 pickle 重建，
    而 `Exception(*args)` 的默认签名一旦改动就会在父进程里炸成 TypeError。
    """

    ext: str = ""
    hint: str = ""

    @classmethod
    def for_format(cls, ext: str, hint: str) -> "ParserUnavailable":
        exc = cls(f"{ext} 在当前部署中无法解析：{hint}")
        exc.ext = ext
        exc.hint = hint
        return exc


# 实测过的失败点 → 修复动作。命中不了就退回通用文案，绝不把原始堆栈写给调用方。
# 措辞里不要写死扩展名：同一个依赖会服务多个格式（pandoc 同时管 .epub 和 .odt，实测），
# 而调用方已经在前缀里带了用户上传的那个扩展名。
_FIX_HINTS = {
    "unstructured_inference.inference.pdf_image": (
        "需要 unstructured-inference>=1.6.10（当前锁在 1.1.1，缺 inference.pdf_image 模块）"
    ),
    "pi_heif": "需要 pi-heif>=1.2,<2",
    "pypdf": "需要 pypdf>=5.6.0",
    "pypandoc": "需要 pypandoc（含 pandoc 可执行文件）",
    "libreoffice": "旧版 Office 格式需要 LibreOffice（soffice）先转成 OOXML",
    "soffice": "旧版 Office 格式需要 LibreOffice（soffice）先转成 OOXML",
}


def _fix_hint(exc: BaseException) -> str:
    haystack = f"{getattr(exc, 'name', '')} {exc}".lower()
    for needle, hint in _FIX_HINTS.items():
        if needle.lower() in haystack:
            return hint
    # 命中不了就不回传异常原文：里面可能有绝对路径、临时目录、依赖版本。
    # 完整堆栈进日志，调用方只拿到「这套部署缺依赖」这个事实。
    return "缺少对应的解析库或可执行文件（完整原因见服务端日志 ametrine.log）"


class _PdfTextLoader:
    """轻量 PDF 文本解析（pypdf）。

    不使用 unstructured 的 PDF 分支：后者要求 unstructured-inference>=1.6.10，
    会把 torch 从 2.5.1 顶到新版本并拖进 CUDA 依赖，和本机推理栈冲突。
    这里只取每页可提取的文本（不做 OCR / 版面还原）；扫描件会给出明确说明。
    """

    def __init__(self, file_path: str, **_: object) -> None:
        self.file_path = file_path

    def load(self) -> List[Document]:
        from pypdf import PdfReader  # noqa: PLC0415（延迟导入：缺 pypdf 时由 load_document 归类为 ParserUnavailable）

        try:
            reader = PdfReader(self.file_path)
            if getattr(reader, "is_encrypted", False):
                try:
                    reader.decrypt("")
                except Exception as exc:  # noqa: BLE001
                    raise ParserUnavailable.for_format(
                        ".pdf", "PDF 已加密，请先移除密码或导出无密码副本"
                    ) from exc
            pages = list(reader.pages)
        except ParserUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ParserUnavailable.for_format(
                ".pdf", f"PDF 解析失败（{type(exc).__name__}），请确认文件未损坏"
            ) from exc
        docs: List[Document] = []
        for index, page in enumerate(pages, start=1):
            try:
                text = (page.extract_text() or "").strip()
            except Exception:  # noqa: BLE001
                text = ""
            if text:
                docs.append(
                    Document(
                        page_content=text,
                        metadata={"source": self.file_path, "page": index},
                    )
                )
        if not docs:
            raise ParserUnavailable.for_format(
                ".pdf",
                "PDF 未提取到文本（可能是扫描件；当前未启用 OCR，请先 OCR 或导出文字版 PDF）",
            )
        return docs


class _OdtTextLoader:
    """ODT 纯文本提取：解压 content.xml，按段落/标题顺序收集文本。

    不依赖 odfpy/pandoc（本机缺少 pandoc 可执行文件）；表格、列表内段落同样会被提取，
    但不还原样式、批注或图片。
    """

    def __init__(self, file_path: str, **_: object) -> None:
        self.file_path = file_path

    def load(self) -> List[Document]:
        try:
            with zipfile.ZipFile(self.file_path) as archive:
                info = archive.getinfo("content.xml")
                if info.file_size > _MAX_ZIP_ENTRY_BYTES:
                    raise ParserUnavailable.for_format(".odt", "content.xml 超过 32MB 上限")
                root = ET.fromstring(archive.read("content.xml"))
        except ParserUnavailable:
            raise
        except (zipfile.BadZipFile, KeyError, ET.ParseError, OSError) as exc:
            raise ParserUnavailable.for_format(
                ".odt", "不是有效的 ODT 文档（缺少可解析的 content.xml）"
            ) from exc

        paragraphs: List[str] = []

        def walk(element: ET.Element) -> None:
            tag = element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""
            if tag in ("p", "h"):
                text = "".join(element.itertext()).strip()
                if text:
                    paragraphs.append(text)
                return
            for child in list(element):
                walk(child)

        walk(root)
        if not paragraphs:
            raise ParserUnavailable.for_format(".odt", "ODT 中未提取到文本")
        return [
            Document(
                page_content="\n\n".join(paragraphs),
                metadata={"source": self.file_path},
            )
        ]


class _HTMLExtractor(HTMLParser):
    _SKIP_TAGS = frozenset({"script", "style", "head"})
    _BLOCK_TAGS = frozenset(
        {
            "p",
            "div",
            "br",
            "li",
            "tr",
            "td",
            "th",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "section",
            "article",
            "blockquote",
            "pre",
            "table",
            "ul",
            "ol",
        }
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: List[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: object) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
        elif tag in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif tag in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(data)

    def text(self) -> str:
        raw = "".join(self._parts).replace("\r", "\n")
        raw = re.sub(r"[ \t\f\v]+", " ", raw)
        raw = re.sub(r" *\n *", "\n", raw)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        return raw.strip()


def _zip_entry_text(archive: zipfile.ZipFile, name: str) -> str:
    info = archive.getinfo(name)
    if info.file_size > _MAX_ZIP_ENTRY_BYTES:
        raise ParserUnavailable.for_format(".epub", f"{name} 超过 32MB 上限")
    return archive.read(name).decode("utf-8", errors="replace")


class _EpubTextLoader:
    """EPUB 纯文本提取：按 OPF spine 顺序读取章节，不依赖 ebooklib/pandoc。

    container.xml/OPF 损坏时退回按 zip 内 xhtml/html 文件名排序；脚本与样式内容会被忽略。
    """

    def __init__(self, file_path: str, **_: object) -> None:
        self.file_path = file_path

    @staticmethod
    def _local(tag: object) -> str:
        return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""

    def _reading_order(self, archive: zipfile.ZipFile, names: set[str]) -> tuple[List[str], str]:
        order: List[str] = []
        title = ""
        opf_path = ""
        if "META-INF/container.xml" in names:
            try:
                container = ET.fromstring(_zip_entry_text(archive, "META-INF/container.xml"))
                for element in container.iter():
                    if self._local(element.tag) == "rootfile":
                        candidate = (element.attrib.get("full-path") or "").strip()
                        if candidate in names:
                            opf_path = candidate
                            break
            except (ET.ParseError, KeyError, ParserUnavailable):
                opf_path = ""
        if opf_path:
            try:
                package = ET.fromstring(_zip_entry_text(archive, opf_path))
                manifest: dict[str, str] = {}
                for element in package.iter():
                    if self._local(element.tag) == "title" and not title:
                        title = (element.text or "").strip()
                    if self._local(element.tag) == "item":
                        manifest[element.attrib.get("id", "")] = element.attrib.get("href", "")
                opf_dir = posixpath.dirname(opf_path)
                for element in package.iter():
                    if self._local(element.tag) != "spine":
                        continue
                    for item_ref in list(element):
                        if self._local(item_ref.tag) != "itemref":
                            continue
                        href = manifest.get(item_ref.attrib.get("idref", ""), "")
                        if not href:
                            continue
                        href = unquote(href.split("#", 1)[0])
                        resolved = posixpath.normpath(posixpath.join(opf_dir, href))
                        if resolved.startswith("../") or resolved not in names:
                            continue
                        order.append(resolved)
            except (ET.ParseError, KeyError, ParserUnavailable):
                order = []
        if not order:
            order = sorted(
                name
                for name in names
                if name.lower().endswith((".xhtml", ".html", ".htm"))
            )
        return order, title

    def load(self) -> List[Document]:
        try:
            with zipfile.ZipFile(self.file_path) as archive:
                names = set(archive.namelist())
                order, title = self._reading_order(archive, names)
                chapters: List[str] = []
                for name in order:
                    try:
                        markup = _zip_entry_text(archive, name)
                    except (KeyError, UnicodeError):
                        continue
                    except ParserUnavailable:
                        raise
                    extractor = _HTMLExtractor()
                    extractor.feed(markup)
                    extractor.close()
                    text = extractor.text()
                    if text:
                        chapters.append(text)
        except ParserUnavailable:
            raise
        except (zipfile.BadZipFile, OSError) as exc:
            raise ParserUnavailable.for_format(
                ".epub", "不是有效的 EPUB 文档（无法解压）"
            ) from exc
        if not chapters:
            raise ParserUnavailable.for_format(".epub", "EPUB 中未提取到文本")
        metadata: dict[str, object] = {"source": self.file_path}
        if title:
            metadata["title"] = title
        return [Document(page_content="\n\n".join(chapters), metadata=metadata)]


LOADER_MAPPING = {
    ".csv": (CSVLoader, {}),
    ".doc": (UnstructuredWordDocumentLoader, {}),
    ".docx": (UnstructuredWordDocumentLoader, {}),
    ".eml": (UnstructuredEmailLoader, {}),
    # epub/odt/pdf 走纯 Python 轻量解析，避免为了 PDF 拉高 torch/推理栈或依赖本机 pandoc/soffice。
    ".epub": (_EpubTextLoader, {}),
    ".html": (UnstructuredHTMLLoader, {}),
    # Markdown 走 TextLoader，不走 UnstructuredMarkdownLoader。
    # 后者会把 md 转成 HTML 再交给 partition_html，而那条路会**在下载 spaCy 句子模型时**
    # 发起联网请求（实测：`Failed to download spaCy model from https://github.com/explosion/...`
    # → 在这台机器上直接 SSL EOF 失败）。Markdown 本来就是纯文本，切分由下面的 splitter 做，
    # 所以这里没有任何理由为了"解析"去联网下载模型 —— 自托管知识库的入库路径
    # 依赖一次外部下载，等于把可用性押在别人家的网络上。
    ".md": (TextLoader, {"encoding": "utf8"}),
    ".markdown": (TextLoader, {"encoding": "utf8"}),
    ".odt": (_OdtTextLoader, {}),
    ".pdf": (_PdfTextLoader, {}),
    ".ppt": (UnstructuredPowerPointLoader, {}),
    ".pptx": (UnstructuredPowerPointLoader, {}),
    ".txt": (TextLoader, {"encoding": "utf8"}),
    # .xls 被移除了：unstructured 0.22.x 里 `unstructured.partition.xls` 这个模块根本不存在
    # （实测 ModuleNotFoundError），Langchain 的 UnstructuredExcelLoader 只是把请求往下传。
    # 留着它等于在界面上邀请用户上传一份永远解析不了的旧格式，而且会以 500 收场。
    # .xlsx 能解析（openpyxl + msoffcrypto-tool），所以旧表格的正确建议是"另存为 .xlsx 再传"。
    ".xlsx": (UnstructuredExcelLoader, {}),
}


def load_document(file_path: str) -> List[Document]:
    ext = "." + file_path.rsplit(".", 1)[-1].lower()
    try:
        if ext in LOADER_MAPPING:
            loader_class, loader_args = LOADER_MAPPING[ext]
            loader = loader_class(file_path, **loader_args)
            return loader.load()
    except ParserUnavailable:
        raise
    except (ImportError, ModuleNotFoundError, OSError) as e:
        # ImportError 覆盖 unstructured 的「Following dependencies are missing: pypandoc」；
        # OSError 覆盖 subprocess 找不到 soffice/pandoc 可执行文件（FileNotFoundError 是其子类）。
        raise ParserUnavailable.for_format(ext, _fix_hint(e)) from e
    raise ValueError(f"不支持的文件类型 {ext or '(无扩展名)'}")


def load_documents(source_dir: str, ignored_files: List[str] = []) -> List[Document]:
    all_files = []
    for ext in LOADER_MAPPING:
        all_files.extend(glob(path.join(source_dir, f"**/*{ext}"), recursive=True))
    filtered_files = [
        file_path for file_path in all_files if file_path not in ignored_files
    ]

    with Pool(processes=cpu_count()) as pool:
        results = []
        with tqdm(total=len(filtered_files), desc="文档加载中", ncols=80) as pbar:
            for i, docs in enumerate(
                pool.imap_unordered(load_document, filtered_files)
            ):
                results.extend(docs)
                pbar.update()

    return results


def process_documents(
    is_multiple: bool, file_path: str, ignored_files: List[str] = []
) -> List[Document]:
    if is_multiple == True:
        documents = load_documents(doc_addr, ignored_files)
    else:
        documents = load_document(file_path=file_path)
    if not documents:
        # 原来是 exit(0)：这是个 SystemExit，在请求线程里会把 uvicorn 进程直接带走 ——
        # 上传一份解析不出内容的文件（扫描件、空 PDF）就足以打死整个后端。
        raise ValueError("文档解析结果为空，请确认文件是否有可提取的文本内容")
    splitter = get_splitter()
    texts = splitter.split_documents(documents)
    return texts
