"""Paired document-authoring fixtures outside the original benchmark corpus."""
from copy import deepcopy
from hashlib import sha256
from html import escape as html_escape
import io
import json
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape
from zipfile import ZipFile, ZipInfo

from resume.constants import MAX_FILE_BYTES

from .dataset import digest
from .documents import CONTENT_TYPES, RELATIONSHIPS, WORD_NS


VERSION = 'resume-realistic-documents-v1'
ROOT = Path(__file__).with_name('data') / 'realistic'
SPECS = (
    ('RBV1-001', 'single'),
    ('RBV1-002', 'columns'),
    ('RBV1-019', 'table'),
    ('RBV1-046', 'bullets'),
    ('RBV1-062', 'header_footer'),
    ('RBV1-050', 'text_box'),
    ('RBV1-087', 'long_project'),
    ('RBV1-098', 'multi_page'),
)
HEADER = 'Serilaya Fictional Resume Portfolio'
FOOTER = 'Synthetic sample for offline evaluation'
LONG_DESCRIPTION = (
    'Compiled weekly records from the fictional campus café, reviewed seasonal differences, and built '
    'a scenario workbook for quiet and busy weeks. Documented how missing receipts were handled, checked '
    'the input totals against the training ledger, and prepared a handover note for the next student team.'
)
REL_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
CT_NS = 'application/vnd.openxmlformats-officedocument.wordprocessingml.'


def cases_from(original):
    source = {case['case_id']: case for case in original}
    cases = []
    for index, (case_id, style) in enumerate(SPECS, 1):
        case = deepcopy(source[case_id])
        case.update(case_id=f'RLDV1-{index:02}', benchmark_version=VERSION, partition='realistic')
        case['metadata'].update(layout=style, formats=['pdf', 'docx'], source_case_id=case_id)
        if style == 'header_footer':
            prefix = HEADER + '\n'
            case['text'] = prefix + case['text'] + '\n' + FOOTER
            for rows in case['expected'].values():
                for row in rows:
                    anchors = row['evidence']
                    for anchor in anchors if isinstance(anchors, list) else [anchors]:
                        for field in ('start', 'end', 'statement_start', 'statement_end'):
                            anchor[field] += len(prefix)
        if style == 'long_project':
            record, = case['expected']['project']
            anchor = next(row for row in record['evidence'] if row['field'] == 'description')
            # Add a fully authored, explicitly labeled paragraph and its
            # independent field anchor. Other annotations retain their offsets.
            record['evidence'].remove(anchor)
            text = case['text']
            prefix = text + '\nDescription: '
            case['text'] = prefix + LONG_DESCRIPTION
            record['fields']['description'] = LONG_DESCRIPTION
            record['evidence'].append({
                'field': 'description', 'start': len(prefix), 'end': len(case['text']), 'excerpt': LONG_DESCRIPTION,
                'statement_start': len(text) + 1, 'statement_end': len(case['text']),
            })
        if style == 'multi_page':
            # Four distinct duties keep the second page substantive. These
            # explicit lines provide neutral layout context, with no new claims.
            case['text'] += (
                '\nAdditional information\nThe evening team received a handover note at the end of every shift.'
                '\nI counted returned crates and recorded missing shelf labels on a clipboard.'
                '\nA supervisor reviewed delivery slips before signing the paper log.'
                '\nRecords for damaged stock moved to a separate folder each Friday.'
            )
            start = case['text'].index('Additional information')
            end = start + len('Additional information')
            case['expected']['sections'].append({'kind': 'other', 'label': 'Additional information',
                'evidence': {'field': None, 'start': start, 'end': end, 'excerpt': 'Additional information',
                             'statement_start': start, 'statement_end': end}})
        cases.append(case)
    return cases


def _is_heading(line, headings):
    return any(line == label or line.startswith(label + ':') for label in headings)


def _columns(lines):
    middle = (len(lines) + 1) // 2
    return lines[:middle], lines[middle:]


def _lines_and_headings(case):
    return case['text'].splitlines(), {section['label'] for section in case['expected']['sections']}


def html_document(case):
    """Print-ready HTML for a real Chromium PDF export."""
    lines, headings = _lines_and_headings(case)
    style = case['metadata']['layout']

    def paragraph(line):
        if line.startswith('- '):
            return f'<ul><li>{html_escape(line[2:])}</li></ul>'
        tag = 'h2' if _is_heading(line, headings) else 'p'
        return f'<{tag}>{html_escape(line)}</{tag}>'

    def block(items):
        return ''.join(map(paragraph, items))

    if style == 'columns':
        left, right = _columns(lines)
        body = f'<div class="columns"><section>{block(left)}</section><section>{block(right)}</section></div>'
    elif style == 'table':
        body = '<table>' + ''.join(f'<tr><td>{paragraph(line)}</td></tr>' for line in lines) + '</table>'
    elif style == 'header_footer':
        body = f'<header>{paragraph(lines[0])}</header>{block(lines[1:-1])}<footer>{paragraph(lines[-1])}</footer>'
    elif style == 'text_box':
        body = block(lines[:-1]) + f'<aside>{paragraph(lines[-1])}</aside>'
    elif style == 'multi_page':
        body = block(lines[:4]) + '<section class="new-page">' + block(lines[4:]) + '</section>'
    else:
        body = block(lines)
    return ('<!doctype html><html><head><meta charset="utf-8"><title>Synthetic résumé</title><style>'
            '@page{size:A4;margin:18mm}body{font:11pt Arial,sans-serif;color:#18253b}'
            'h2{font-size:13pt;margin:14pt 0 5pt;border-bottom:1px solid #acb7c7}'
            'p,li{line-height:1.35;margin:5pt 0}header,footer{border-top:1px solid #acb7c7}'
            '.columns{display:grid;grid-template-columns:1fr 1fr;gap:12mm}'
            'table{border-collapse:collapse;width:100%}td{border:1px solid #acb7c7;padding:8pt}'
            'aside{border:1px solid #acb7c7;padding:8pt;width:60%;background:#eef2f7}'
            '.new-page{break-before:page}</style></head><body>' + body + '</body></html>')


def docx_document(case):
    """Author deterministic OOXML with styles, lists, section and layout features."""
    lines, headings = _lines_and_headings(case)
    style = case['metadata']['layout']
    overrides = {'styles': 'styles', 'numbering': 'numbering'}
    relationships = {'style': ('styles', 'styles.xml'), 'num': ('numbering', 'numbering.xml')}
    xml = {
        'word/styles.xml': f'<w:styles xmlns:w="{WORD_NS}">'
            '<w:style w:type="paragraph" w:styleId="BenchHeading"><w:name w:val="Resume Heading"/>'
            '<w:pPr><w:keepNext/><w:spacing w:before="180" w:after="70"/></w:pPr>'
            '<w:rPr><w:b/><w:color w:val="18253B"/><w:sz w:val="26"/></w:rPr></w:style></w:styles>',
        'word/numbering.xml': f'<w:numbering xmlns:w="{WORD_NS}"><w:abstractNum w:abstractNumId="1">'
            '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="•"/>'
            '<w:lvlJc w:val="left"/></w:lvl></w:abstractNum>'
            '<w:num w:numId="1"><w:abstractNumId w:val="1"/></w:num></w:numbering>',
    }

    def paragraph(line):
        properties = ''
        if _is_heading(line, headings):
            properties = '<w:pStyle w:val="BenchHeading"/>'
        elif line.startswith('- '):
            properties = '<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>'
            line = line[2:]
        return (f'<w:p><w:pPr>{properties}</w:pPr><w:r>'
                f'<w:t xml:space="preserve">{xml_escape(line)}</w:t></w:r></w:p>')

    def block(rows):
        return ''.join(map(paragraph, rows))

    section = ''
    if style == 'columns':
        left, right = _columns(lines)
        body = block(left) + '<w:p><w:r><w:br w:type="column"/></w:r></w:p>' + block(right)
        section = '<w:cols w:num="2" w:space="560"/>'
    elif style == 'table':
        body = '<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/></w:tblPr><w:tblGrid><w:gridCol w:w="8800"/></w:tblGrid>'
        body += ''.join(f'<w:tr><w:tc>{paragraph(line)}</w:tc></w:tr>' for line in lines) + '</w:tbl>'
    elif style == 'header_footer':
        body = block(lines[1:-1])
        for kind, line in (('header', lines[0]), ('footer', lines[-1])):
            name = f'{kind}1.xml'
            overrides[f'{kind}1'] = kind
            relationships[kind] = (kind, name)
            tag = 'hdr' if kind == 'header' else 'ftr'
            xml[f'word/{name}'] = f'<w:{tag} xmlns:w="{WORD_NS}">{paragraph(line)}</w:{tag}>'
            section += f'<w:{kind}Reference w:type="default" r:id="{kind}"/>'
    elif style == 'text_box':
        body = block(lines[:-1]) + (
            '<w:p><w:r><w:pict><v:rect style="width:280pt;height:34pt"><v:textbox>'
            f'<w:txbxContent>{paragraph(lines[-1])}</w:txbxContent>'
            '</v:textbox></v:rect></w:pict></w:r></w:p>'
        )
    elif style == 'multi_page':
        body = block(lines[:4]) + '<w:p><w:r><w:br w:type="page"/></w:r></w:p>' + block(lines[4:])
    else:
        body = block(lines)
    xml['word/document.xml'] = (f'<w:document xmlns:w="{WORD_NS}" xmlns:r="{REL_NS}" '
                                f'xmlns:v="urn:schemas-microsoft-com:vml"><w:body>{body}<w:sectPr>{section}'
                                '</w:sectPr></w:body></w:document>')
    xml['[Content_Types].xml'] = CONTENT_TYPES.replace('</Types>',
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>' + ''.join(
            f'<Override PartName="/word/{name}.xml" ContentType="{CT_NS}{kind}+xml"/>'
            for name, kind in overrides.items()) + '</Types>')
    xml['_rels/.rels'] = RELATIONSHIPS
    xml['word/_rels/document.xml.rels'] = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + ''.join(f'<Relationship Id="{rid}" Type="{REL_NS}/{kind}" Target="{name}"/>'
                  for rid, (kind, name) in relationships.items()) + '</Relationships>')
    output = io.BytesIO()
    with ZipFile(output, 'w') as archive:
        for name, value in sorted(xml.items()):
            archive.writestr(ZipInfo(name), value.encode('utf-8'))
    return output.getvalue()


def fingerprints(case, pdf_bytes):
    return {'source': digest(case['text']), 'ground_truth': digest(case['expected']),
            'pdf': sha256(pdf_bytes).hexdigest(), 'docx': sha256(docx_document(case)).hexdigest()}


def load_realistic(original, lookup):
    from .dataset import _validate_case

    cases = cases_from(original)
    manifest = json.loads((ROOT / 'manifest.json').read_text(encoding='utf-8'))
    if manifest['version'] != VERSION or set(manifest['cases']) != {case['case_id'] for case in cases}:
        raise ValueError('Realistic fixture manifest does not match the case definitions.')
    data = {}
    for case in cases:
        # Realistic layouts are defined by SPECS. Validate all other metadata
        # and annotations with the original benchmark's schema validator.
        compatible = {**case, 'metadata': {**case['metadata'], 'layout': 'single', 'formats': ['text', 'pdf', 'docx']}}
        errors = _validate_case(compatible, lookup)
        case_id = case['case_id']
        if errors:
            raise ValueError(f'{case_id}: ' + '; '.join(errors))
        pdf = (ROOT / f'{case_id}.pdf').read_bytes()
        if fingerprints(case, pdf) != manifest['cases'][case_id]:
            raise ValueError(f'{case_id}: Realistic fixture hashes changed.')
        for fmt, payload in (('pdf', pdf), ('docx', docx_document(case))):
            if not 0 < len(payload) <= MAX_FILE_BYTES:
                raise ValueError(f'{case_id}: {fmt} exceeds document limits.')
            data[case_id, fmt] = payload
    return cases, manifest, data
