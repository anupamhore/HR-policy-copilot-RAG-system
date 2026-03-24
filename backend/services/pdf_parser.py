"""
PDF parsing service using pdfplumber for accurate text + table extraction.
Returns structured page-level content with table detection.
"""
from __future__ import annotations
import io
from dataclasses import dataclass, field
from typing import Optional
import pdfplumber


@dataclass
class TableContent:
    page_number: int
    headers: list[str]
    rows: list[list[str]]

    def to_text(self) -> str:
        """Convert table to pipe-delimited text for embedding."""
        lines = []
        if self.headers:
            lines.append(" | ".join(str(h) for h in self.headers))
            lines.append("-" * (sum(len(str(h)) for h in self.headers) + 3 * len(self.headers)))
        for row in self.rows:
            lines.append(" | ".join(str(c) if c is not None else "" for c in row))
        return "\n".join(lines)


@dataclass
class PageContent:
    page_number: int          # 1-indexed
    text: str                 # plain text (tables replaced with markers)
    tables: list[TableContent] = field(default_factory=list)

    def full_text(self) -> str:
        """Text with table content inlined."""
        result = self.text
        for i, tbl in enumerate(self.tables):
            placeholder = f"[TABLE_{i+1}_PAGE_{self.page_number}]"
            table_text = f"\n--- Table {i+1} (Page {self.page_number}) ---\n{tbl.to_text()}\n---\n"
            result = result.replace(placeholder, table_text)
        return result


@dataclass
class ParsedDocument:
    filename: str
    pages: list[PageContent]
    page_count: int
    char_count: int

    @property
    def full_text(self) -> str:
        return "\n\n".join(p.full_text() for p in self.pages)

    @property
    def all_tables(self) -> list[TableContent]:
        tables = []
        for p in self.pages:
            tables.extend(p.tables)
        return tables


def parse_pdf(file_bytes: bytes, filename: str) -> ParsedDocument:
    """
    Parse a PDF into structured page content with table detection.
    Tables are extracted separately and also kept inline in text.
    """
    pages: list[PageContent] = []

    with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
        for page_num, page in enumerate(pdf.pages, start=1):
            # Extract tables first
            tables_on_page: list[TableContent] = []
            raw_tables = page.extract_tables()

            for tbl_data in (raw_tables or []):
                if not tbl_data:
                    continue
                # First non-empty row treated as headers if it looks like headers
                headers = [str(c) if c is not None else "" for c in tbl_data[0]]
                rows = [
                    [str(c) if c is not None else "" for c in row]
                    for row in tbl_data[1:]
                ]
                tables_on_page.append(
                    TableContent(
                        page_number=page_num,
                        headers=headers,
                        rows=rows,
                    )
                )

            # Extract text; pdfplumber keeps table areas as whitespace
            raw_text = page.extract_text(x_tolerance=2, y_tolerance=2) or ""

            # Inject table placeholders at end of page text
            text_with_placeholders = raw_text
            for i in range(len(tables_on_page)):
                text_with_placeholders += f"\n[TABLE_{i+1}_PAGE_{page_num}]"

            pages.append(
                PageContent(
                    page_number=page_num,
                    text=text_with_placeholders,
                    tables=tables_on_page,
                )
            )

    full = "\n\n".join(p.full_text() for p in pages)
    return ParsedDocument(
        filename=filename,
        pages=pages,
        page_count=len(pages),
        char_count=len(full),
    )
