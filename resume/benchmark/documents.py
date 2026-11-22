"""Create deterministic PDF and DOCX bytes without opening external resources."""
import io
import textwrap
from xml.sax.saxutils import escape
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from pypdf import PdfWriter
from pypdf.generic import ArrayObject, ByteStringObject, DecodedStreamObject, DictionaryObject, NameObject

from resume.constants import MAX_FILE_BYTES

CONTENT_TYPES = (
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument'
    '.wordprocessingml.document.main+xml"/></Types>'
)
RELATIONSHIPS = (
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
    'relationships/officeDocument" Target="word/document.xml"/></Relationships>'
)
WORD_NS = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
NEGATIVE_SPECS = (
    ('NEG-empty', 'pdf', 'resource_limit', lambda: b''),
    ('NEG-corrupt-pdf', 'pdf', 'invalid_pdf', lambda: b'%PDF-1.7\nmalformed\n%%EOF'),
    ('NEG-corrupt-docx', 'docx', 'invalid_docx', lambda: b'PK\x03\x04invalid'),
    ('NEG-unsupported', 'txt', 'resource_limit', lambda: b'Fictional text document'),
    ('NEG-blank-pdf', 'pdf', 'no_extractable_text', lambda: pdf_bytes('')),
    ('NEG-blank-docx', 'docx', 'no_extractable_text', lambda: docx_bytes('')),
    ('NEG-encrypted', 'pdf', 'encrypted_pdf', lambda: pdf_bytes('Synthetic locked document', encrypted=True)),
)


class _EncryptedControlWriter(PdfWriter):
    """A fixed PDF ID only for the fictional encrypted control."""

    def generate_file_identifiers(self):
        identifier = ByteStringObject(b'resume-bench-v1!')
        self._ID = ArrayObject([identifier, identifier])


def _layout_rows(text, layout):
    lines = text.splitlines()
    if layout not in ('columns', 'table') or len(lines) < 2:
        return [(line,) for line in lines]
    if layout == 'table':
        return [tuple(lines[offset:offset + 2]) for offset in range(0, len(lines), 2)]
    middle = (len(lines) + 1) // 2
    return [(lines[index], lines[index + middle] if index + middle < len(lines) else '')
            for index in range(middle)]


def pdf_bytes(text, layout='single', *, encrypted=False):
    writer = _EncryptedControlWriter() if encrypted else PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    if text:
        names = {NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'),
                 NameObject('/BaseFont'): NameObject('/Helvetica'), NameObject('/Encoding'): NameObject('/WinAnsiEncoding')}
        page[NameObject('/Resources')] = DictionaryObject({
            NameObject('/Font'): DictionaryObject({NameObject('/F1'): DictionaryObject(names)}),
        })
        operations = []
        y = 745
        for row in _layout_rows(text, layout):
            wrapped = [textwrap.wrap(line, 49 if len(row) > 1 else 100, replace_whitespace=False,
                                     break_on_hyphens=False, break_long_words=False,
                                     drop_whitespace=True) or [''] for line in row]
            for index, lines in enumerate(wrapped):
                for line_index, line in enumerate(lines):
                    safe = line.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
                    operations.append(f'BT /F1 10 Tf {42 + index * 283} {y - line_index * 13} Td ({safe}) Tj ET')
            if layout == 'table' and len(row) > 1:
                operations.append(f'42 {y - 4} m 570 {y - 4} l S')
            y -= max(map(len, wrapped)) * 13 + 4
        if y < 35:
            raise ValueError('Synthetic PDF exceeded the fixture page layout.')
        stream = DecodedStreamObject()
        stream.set_data('\n'.join(operations).encode('cp1252'))
        page[NameObject('/Contents')] = writer._add_object(stream)
    if encrypted:
        writer.encrypt('benchmark-synthetic-password', algorithm='RC4-40')
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _paragraph(text):
    return f'<w:p><w:r><w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>'


def docx_bytes(text, layout='single'):
    rows = _layout_rows(text, layout)
    if layout in ('table', 'columns'):
        body = '<w:tbl>' + ''.join(
            '<w:tr>' + ''.join(f'<w:tc>{_paragraph(cell)}</w:tc>' for cell in row) + '</w:tr>'
            for row in rows) + '</w:tbl>'
    else:
        body = ''.join(_paragraph(row[0]) for row in rows)
    document = f'<w:document xmlns:w="{WORD_NS}"><w:body>{body}</w:body></w:document>'
    output = io.BytesIO()
    with ZipFile(output, 'w') as archive:
        for name, xml in (('[Content_Types].xml', CONTENT_TYPES), ('_rels/.rels', RELATIONSHIPS),
                          ('word/document.xml', document)):
            archive.writestr(ZipInfo(name), xml.encode('utf-8'), compress_type=ZIP_STORED)
    return output.getvalue()


def generate(case, format_name):
    writer = {'pdf': pdf_bytes, 'docx': docx_bytes}[format_name]
    data = writer(case['text'], case['metadata']['layout'])
    if not 0 < len(data) <= MAX_FILE_BYTES:
        raise ValueError(f'Document variant exceeded upload limits: {case["case_id"]} {format_name}')
    return data
