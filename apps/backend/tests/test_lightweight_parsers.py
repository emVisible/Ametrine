"""轻量文档解析回退：PDF(pypdf) / ODT / EPUB 不依赖重型 unstructured 或本机 pandoc/soffice。"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from src.vector.documents.capabilities import parser_capabilities
from src.vector.documents.loader import ParserUnavailable, load_document


def _write_zip(path: Path, files: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return path


def test_parser_capabilities_expose_lightweight_formats():
    caps = parser_capabilities()
    for ext in (".pdf", ".odt", ".epub"):
        assert ext in caps["supported"]
        assert ext in caps["available"], f"{ext} 应由轻量解析器提供"


def test_pdf_loader_extracts_pages_and_drops_empty_pages(tmp_path, monkeypatch):
    class FakePage:
        def __init__(self, value: str):
            self.value = value

        def extract_text(self) -> str:
            return self.value

    class FakeReader:
        is_encrypted = False

        def __init__(self, _path: str):
            self.pages = [FakePage("第一页 文本\n"), FakePage("  "), FakePage("第三页 文本")]

    monkeypatch.setattr("pypdf.PdfReader", FakeReader)
    path = tmp_path / "report.pdf"
    path.write_bytes(b"%PDF-1.4 placeholder")

    docs = load_document(str(path))

    assert [doc.page_content for doc in docs] == ["第一页 文本", "第三页 文本"]
    assert [doc.metadata.get("page") for doc in docs] == [1, 3]
    assert all(doc.metadata.get("source") == str(path) for doc in docs)


def test_pdf_loader_invalid_file_is_parser_unavailable(tmp_path):
    path = tmp_path / "broken.pdf"
    path.write_bytes(b"not a pdf")
    with pytest.raises(ParserUnavailable) as exc:
        load_document(str(path))
    assert exc.value.ext == ".pdf"
    assert exc.value.hint


def test_pdf_loader_rejects_scanned_without_text(tmp_path, monkeypatch):
    class EmptyPage:
        def extract_text(self) -> str:
            return ""

    class EmptyReader:
        is_encrypted = False

        def __init__(self, _path: str):
            self.pages = [EmptyPage()]

    monkeypatch.setattr("pypdf.PdfReader", EmptyReader)
    path = tmp_path / "scan.pdf"
    path.write_bytes(b"%PDF-1.4 placeholder")
    with pytest.raises(ParserUnavailable) as exc:
        load_document(str(path))
    assert "OCR" in exc.value.hint


def test_odt_loader_reads_paragraphs_headings_and_table_cells(tmp_path):
    content_xml = """<?xml version="1.0" encoding="UTF-8"?>
<office:document-content
  xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
  xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
  xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0">
  <office:body>
    <office:text>
      <text:h>项目背景</text:h>
      <text:p>客户要求 <text:span>保密</text:span> 处理。</text:p>
      <table:table>
        <table:table-row>
          <table:table-cell><text:p>表格单元格内容</text:p></table:table-cell>
        </table:table-row>
      </table:table>
    </office:text>
  </office:body>
</office:document-content>"""
    path = _write_zip(
        tmp_path / "brief.odt",
        {"mimetype": "application/vnd.oasis.opendocument.text", "content.xml": content_xml},
    )

    docs = load_document(str(path))

    assert len(docs) == 1
    assert "项目背景" in docs[0].page_content
    assert "客户要求 保密 处理。" in docs[0].page_content
    assert "表格单元格内容" in docs[0].page_content
    assert docs[0].metadata.get("source") == str(path)


def test_odt_loader_invalid_zip_is_parser_unavailable(tmp_path):
    path = tmp_path / "broken.odt"
    path.write_bytes(b"not a zip")
    with pytest.raises(ParserUnavailable) as exc:
        load_document(str(path))
    assert exc.value.ext == ".odt"


def test_epub_loader_follows_spine_and_skips_script_text(tmp_path):
    container = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>"""
    opf = """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>测试书</dc:title>
  </metadata>
  <manifest>
    <item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="c2" href="ch2.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine>
    <itemref idref="c2"/>
    <itemref idref="c1"/>
  </spine>
</package>"""
    ch1 = "<html><body><h1>第一章</h1><p>第一段内容</p></body></html>"
    ch2 = (
        "<html><body><p>第二章内容</p>"
        "<script>DROP-THIS-SCRIPT</script>"
        "<p>第二章结尾</p></body></html>"
    )
    path = _write_zip(
        tmp_path / "book.epub",
        {
            "mimetype": "application/epub+zip",
            "META-INF/container.xml": container,
            "OEBPS/content.opf": opf,
            "OEBPS/ch1.xhtml": ch1,
            "OEBPS/ch2.xhtml": ch2,
        },
    )

    docs = load_document(str(path))

    assert len(docs) == 1
    text = docs[0].page_content
    assert docs[0].metadata.get("title") == "测试书"
    assert "第二章内容" in text and "第一章" in text
    assert text.index("第二章内容") < text.index("第一章")  # 按 spine 顺序，不是文件名顺序
    assert "DROP-THIS-SCRIPT" not in text


def test_epub_loader_falls_back_to_html_files_when_opf_missing(tmp_path):
    path = _write_zip(
        tmp_path / "loose.epub",
        {
            "chapter1.xhtml": "<html><body><p>只有章节</p></body></html>",
        },
    )
    docs = load_document(str(path))
    assert "只有章节" in docs[0].page_content
