import json
import os
import re
from xml.sax.saxutils import escape
from io import BytesIO
from datetime import datetime

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER
from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
                                 Image as RLImage, KeepTogether, HRFlowable)

import database as db
from vida_util import portaria_titulo, processo_comissao

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SCREENSHOTS_DIR = os.path.join(BASE_DIR, 'screenshots')

METODOLOGIA_LABELS = {
    'M1': 'M1 – Pesquisa de Mercado',
    'M2': 'M2 – Acervo Patrimonial',
    'M3': 'M3 – Correção IPCA',
}

REFERENCIA_PRECO_LABELS = {
    'usado_identico':   'Bem usado idêntico',
    'usado_similar':    'Bem usado com similar potencial de serviço',
    'novo_equivalente': 'Bem novo equivalente',
}

# Chaves antigas (antes de 12/2026) → chaves atuais. Usado na migração do banco
# e para aceitar pacotes offline gerados antes da mudança.
REFERENCIA_PRECO_LEGADO = {
    'usado_igual':  'usado_identico',
    'novo_igual':   'novo_equivalente',
    'novo_similar': 'novo_equivalente',
}
REFERENCIA_PRECO_LEGADO_LABELS = {
    'Usado e igual':   'usado_identico',
    'Usado e similar': 'usado_similar',
    'Novo e igual':    'novo_equivalente',
    'Novo e similar':  'novo_equivalente',
}

PAGE_MARGIN = 1.5 * cm
USABLE_WIDTH = A4[0] - 2 * PAGE_MARGIN

IMAGES_PER_ROW = 2
IMG_GAP = 0.3 * cm
IMG_SIZE = (USABLE_WIDTH - (IMAGES_PER_ROW - 1) * IMG_GAP) / IMAGES_PER_ROW

NRP_CHUNK = 200  # NRPs por parágrafo na lista completa (permite quebra de página)


def _strip_codigo(material):
    if not material:
        return ''
    return re.sub(r'\s*\(\d+\)\s*$', '', material).strip()


def _brl(value):
    if value is None:
        return 'N/D'
    return f"R$ {value:,.2f}".replace(',', 'X').replace('.', ',').replace('X', '.')


def _planilha_curta(planilha):
    if planilha and ' - ' in planilha:
        return planilha.split(' - ', 1)[1]
    return planilha or ''


def _group_reviews(rows):
    """Agrupa avaliações idênticas: mesmo grupo de bem (planilha+tipo+material+marca+modelo)
    e mesmos dados de avaliação viram uma única entrada no relatório, listando os NRPs."""
    groups = {}
    order = []
    for r in rows:
        key = (
            r['planilha'], r['tipo'] or '', r['material'] or '', r['marca'] or '', r['modelo'] or '',
            r['valor_mercado'], r['metodologia'], r['ipca_percentual'], r['observacao'] or '',
            r['referencia_preco'] or '', tuple(r['screenshot_paths']), r['user_id'],
            json.dumps(r.get('acervo_ref') or [], sort_keys=True),
        )
        if key not in groups:
            groups[key] = {
                'planilha': r['planilha'],
                'tipo': r['tipo'],
                'material': r['material'],
                'marca': r['marca'],
                'modelo': r['modelo'],
                'valor_mercado': r['valor_mercado'],
                'metodologia': r['metodologia'] or 'M1',
                'ipca_percentual': r['ipca_percentual'],
                'observacao': r['observacao'],
                'referencia_preco': r['referencia_preco'],
                'origem': r['origem'],
                'screenshot_paths': r['screenshot_paths'],
                'acervo_ref': r.get('acervo_ref') or [],
                'avaliador': r['avaliador'],
                'updated_at': r['updated_at'],
                'nrps': [],
            }
            order.append(key)
        groups[key]['nrps'].append(r['nrp'])
    return [groups[k] for k in order]


def _acervo_linha(a):
    """Um bem (ou grupo de bens iguais) do acervo usado na M2, para o relatório."""
    nrp = f"NRP {a.get('nrp')}"
    qtd = a.get('quantidade') or 1
    if qtd > 1:
        outros = [str(n) for n in (a.get('nrps') or []) if n != a.get('nrp')]
        nrp += f" e mais {qtd - 1} bem(ns) iguais"
        if outros:
            amostra = ', '.join(outros[:20]) + (', …' if len(outros) > 20 else '')
            nrp += f" ({amostra})"
    marca_modelo = ' '.join(x for x in (a.get('marca'), a.get('modelo')) if x)
    de, ate = a.get('tombamento_de'), a.get('tombamento_ate')
    tomb = f"{de} a {ate}" if de and ate and de != ate else (ate or de or '—')
    partes = [f"<b>{escape(nrp)}</b>", escape(a.get('material') or ''), escape(marca_modelo),
              f"ND {a.get('natureza_despesa') or '—'}", f"tombamento: {escape(tomb)}",
              f"valor de aquisição: {_brl(a.get('valor'))}"]
    return '• ' + ' · '.join(p for p in partes if p)


def _build_styles():
    styles = getSampleStyleSheet()
    return {
        'title': styles['Title'],
        'subtitle': ParagraphStyle('Subtitle', parent=styles['Normal'], fontSize=10,
                                    textColor=colors.grey, alignment=TA_CENTER),
        'heading': ParagraphStyle('EntryHeading', parent=styles['Heading4'], spaceAfter=2),
        'label': ParagraphStyle('Label', parent=styles['Normal'], fontSize=9, leading=13),
        'obs': ParagraphStyle('Obs', parent=styles['Normal'], fontSize=9, leading=13,
                               textColor=colors.HexColor('#555555')),
        'nrps': ParagraphStyle('Nrps', parent=styles['Normal'], fontSize=8, leading=11,
                                textColor=colors.HexColor('#444444')),
        'acervo': ParagraphStyle('Acervo', parent=styles['Normal'], fontSize=8.5, leading=12,
                                  leftIndent=10, textColor=colors.HexColor('#333333')),
        'empty': styles['Normal'],
    }


def _image_grid(paths):
    flowables = []
    for path in paths:
        full_path = os.path.join(SCREENSHOTS_DIR, os.path.basename(path))
        if not os.path.exists(full_path):
            continue
        try:
            flowables.append(RLImage(full_path, width=IMG_SIZE, height=IMG_SIZE, kind='proportional'))
        except Exception:
            continue
    if not flowables:
        return None

    rows = []
    for i in range(0, len(flowables), IMAGES_PER_ROW):
        row = flowables[i:i + IMAGES_PER_ROW]
        row += [''] * (IMAGES_PER_ROW - len(row))
        rows.append(row)

    table = Table(rows, hAlign='LEFT')
    table.setStyle(TableStyle([
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-2, -1), IMG_GAP),
        ('RIGHTPADDING', (-1, 0), (-1, -1), 0),
        ('TOPPADDING', (0, 0), (-1, -1), IMG_GAP),
        ('BOTTOMPADDING', (0, 0), (-1, -1), IMG_GAP),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
    ]))
    return table


def _entry_block(e, styles):
    block = []
    titulo = _strip_codigo(e['material']) or '(sem descrição de material)'
    complemento = f"{e['marca'] or ''} {e['modelo'] or ''}".strip()
    if complemento:
        titulo += f" — {complemento}"
    block.append(Paragraph(titulo, styles['heading']))

    nrps = sorted(e['nrps'], key=_nrp_sort_key)
    if len(nrps) == 1:
        block.append(Paragraph(f"<b>NRP:</b> {nrps[0]}", styles['label']))
    else:
        block.append(Paragraph(
            f"<b>NRP:</b> {len(nrps)} bens idênticos (lista completa abaixo)", styles['label']
        ))
    block.append(Paragraph(
        f"<b>Planilha:</b> {_planilha_curta(e['planilha'])} "
        f"&nbsp;·&nbsp; <b>Tipo:</b> {e['tipo'] or 'Principal'}",
        styles['label']
    ))

    met_label = METODOLOGIA_LABELS.get(e['metodologia'], e['metodologia'])
    if e['metodologia'] == 'M3' and e['ipca_percentual'] is not None:
        met_label += f" ({e['ipca_percentual']:.2f}% IPCA)"
    block.append(Paragraph(f"<b>Metodologia:</b> {met_label}", styles['label']))
    block.append(Paragraph(f"<b>Valor de mercado:</b> {_brl(e['valor_mercado'])}", styles['label']))
    if e['referencia_preco']:
        ref_label = REFERENCIA_PRECO_LABELS.get(e['referencia_preco'], e['referencia_preco'])
        block.append(Paragraph(f"<b>Referência de preço:</b> {ref_label}", styles['label']))
    if e['acervo_ref']:
        block.append(Paragraph("<b>Bens do acervo patrimonial (SIGMAS) usados como referência:</b>",
                               styles['label']))
        for a in e['acervo_ref']:
            block.append(Paragraph(_acervo_linha(a), styles['acervo']))

    local = db.utc_para_local(e['updated_at'])
    data_txt = local.strftime('%d/%m/%Y %H:%M') if local else '—'
    block.append(Paragraph(
        f"<b>Avaliado por:</b> {e['avaliador'] or '—'} &nbsp;·&nbsp; <b>Data:</b> {data_txt}"
        + (" &nbsp;·&nbsp; <i>importado de pacote offline</i>" if e['origem'] == 'offline' else ''),
        styles['label']
    ))

    if e['observacao']:
        block.append(Paragraph(f"<b>Observação:</b> {e['observacao']}", styles['obs']))

    img_table = _image_grid(e['screenshot_paths'])
    if img_table:
        block.append(Spacer(1, 0.15 * cm))
        block.append(img_table)

    # Lista completa de NRPs fica fora do KeepTogether: em grupos grandes ocupa
    # várias páginas e precisa poder quebrar livremente.
    tail = []
    if len(nrps) > 1:
        tail.append(Spacer(1, 0.15 * cm))
        tail.append(Paragraph(f"<b>NRPs incluídos ({len(nrps)}):</b>", styles['label']))
        for i in range(0, len(nrps), NRP_CHUNK):
            tail.append(Paragraph(', '.join(map(str, nrps[i:i + NRP_CHUNK])), styles['nrps']))

    tail.append(Spacer(1, 0.25 * cm))
    tail.append(HRFlowable(width='100%', color=colors.HexColor('#e0e0e0')))
    tail.append(Spacer(1, 0.25 * cm))
    return block, tail


def _nrp_sort_key(nrp):
    s = str(nrp).strip()
    return (0, int(s), '') if s.isdigit() else (1, 0, s)


def generate_pdf_report(user_id=None, user_name=None):
    """Gera o relatório em PDF dos bens já avaliados e retorna os bytes do arquivo.
    Se user_id for informado, restringe às avaliações feitas por aquele servidor."""
    rows = db.get_reviews_for_report(user_id)
    entries = _group_reviews(rows)
    styles = _build_styles()

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        topMargin=PAGE_MARGIN, bottomMargin=PAGE_MARGIN,
        leftMargin=PAGE_MARGIN, rightMargin=PAGE_MARGIN,
    )

    story = []
    title = 'Relatório de Bens Reavaliados'
    if user_name:
        title += f' — {user_name}'
    story.append(Paragraph(title, styles['title']))

    comissao = [escape(t) for t in (portaria_titulo(), processo_comissao() and
                                    f'Processo nº {processo_comissao()}') if t]
    if comissao:
        story.append(Paragraph(' &nbsp;·&nbsp; '.join(comissao), styles['subtitle']))

    total_bens = sum(len(e['nrps']) for e in entries)
    story.append(Paragraph(
        f"Gerado em {datetime.now().strftime('%d/%m/%Y %H:%M')} "
        f"&nbsp;·&nbsp; {len(entries)} avaliação(ões) "
        f"&nbsp;·&nbsp; {total_bens} bem(ns)",
        styles['subtitle']
    ))
    story.append(Spacer(1, 0.6 * cm))
    story.append(HRFlowable(width='100%', color=colors.HexColor('#cccccc')))
    story.append(Spacer(1, 0.4 * cm))

    if not entries:
        story.append(Paragraph('Nenhum bem avaliado encontrado.', styles['empty']))
    else:
        for e in entries:
            block, tail = _entry_block(e, styles)
            story.append(KeepTogether(block))
            story.extend(tail)

    doc.build(story)
    buffer.seek(0)
    return buffer.getvalue()
