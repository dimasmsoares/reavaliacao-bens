import os
import shutil
from datetime import datetime
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from database import get_db, get_distinct_planilhas

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PLANILHAS_DIR = os.path.join(BASE_DIR, 'planilhas_excel')
OUTPUT_DIR = os.path.join(BASE_DIR, 'output')

VMB_COL = 10          # Coluna "VALOR DE MERCADO (VMB)" (a 11 é o EC e não é tocada)

# Cabeçalho das planilhas originais (Relatório Genérico do SIGMAS).
# Usado no arquivo gerado para os bens importados pela API do SIGMAS.
SIGMAS_HEADERS = [
    'Natureza de Despesa', 'Material', 'NRP', 'TIPO', 'Marca', 'Modelo',
    'Data de Tombamento', 'Valor Contabil', 'Valor Atual', 'VALOR DE MERCADO (VMB)',
    'ESTADO DE CONSERVAÇÃO (EC)',
    'PUB (PERÍODO DE UTILIZAÇÃO DO BEM – DECORRIDO - Anos',
    'FATOR PUB', 'PVU (PERÍODO DE VIDA ÚTIL – REMANESCENTE - Anos)', 'FATOR PVU',
    'FATOR DE REAVALIAÇÃO (FR)', 'VALOR DO BEM REAVALIADO (VBR)', 'Situação do Bem',
]


def _export_original(planilha, rows, date_str):
    """Copia o Excel original e preenche só a coluna VMB nas linhas dos bens
    (nenhuma coluna é acrescentada)."""
    src = os.path.join(PLANILHAS_DIR, planilha + '.xlsx')
    if not os.path.exists(src):
        return None
    dst = os.path.join(OUTPUT_DIR, f"{planilha}_avaliado_{date_str}.xlsx")
    shutil.copy2(src, dst)

    wb = openpyxl.load_workbook(dst)
    ws = wb.active
    for r in rows:
        ws.cell(row=r['row_index'], column=VMB_COL).value = r['valor_mercado']
    wb.save(dst)
    wb.close()
    return os.path.basename(dst)


def _export_sigmas(planilha, rows, date_str):
    """Gera um Excel novo, no layout das planilhas originais, com os bens avaliados
    que vieram da API do SIGMAS (eles não têm linha em nenhuma planilha original)."""
    dst = os.path.join(OUTPUT_DIR, f"{planilha}_SIGMAS_avaliado_{date_str}.xlsx")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Avaliação'
    ws.cell(row=1, column=1, value=f'{planilha} — bens importados do SIGMAS').font = \
        Font(bold=True, size=12)
    header_row = 3
    fill = PatternFill('solid', fgColor='DDEBF7')
    for col, text in enumerate(SIGMAS_HEADERS, start=1):
        c = ws.cell(row=header_row, column=col, value=text)
        c.font = Font(bold=True)
        c.fill = fill
        c.alignment = Alignment(wrap_text=True, vertical='center')
        ws.column_dimensions[c.column_letter].width = 18
    ws.column_dimensions['B'].width = 40
    ws.column_dimensions['F'].width = 30
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)

    for i, r in enumerate(rows, start=header_row + 1):
        nrp = r['nrp']
        values = {
            1: r['natureza_despesa'], 2: r['material'],
            3: int(nrp) if nrp and nrp.isdigit() else nrp,
            4: r['tipo'], 5: r['marca'], 6: r['modelo'], 7: r['data_tombamento'],
            8: r['valor_contabil'], 9: r['valor_atual'], VMB_COL: r['valor_mercado'],
        }
        for col, v in values.items():
            ws.cell(row=i, column=col, value=v)
        for col in (8, 9, VMB_COL):
            ws.cell(row=i, column=col).number_format = '#,##0.00'
    wb.save(dst)
    wb.close()
    return os.path.basename(dst)


def export_all():
    """
    Para cada planilha com bens avaliados:
    - bens vindos do Excel: cópia do original na pasta output/ com a coluna VMB
      preenchida (nenhuma coluna é acrescentada);
    - bens importados do SIGMAS: arquivo gerado <planilha>_SIGMAS_avaliado_<data>.xlsx
      com as mesmas 18 colunas das planilhas originais.
    Retorna lista dos arquivos gerados.
    """
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    date_str = datetime.now().strftime('%Y%m%d_%H%M')
    exported = []

    conn = get_db()
    for planilha in get_distinct_planilhas():
        rows = conn.execute("""
            SELECT a.*, r.valor_mercado
            FROM assets a
            JOIN reviews r ON a.id = r.asset_id
            WHERE a.planilha = ?
            ORDER BY a.row_index
        """, (planilha,)).fetchall()
        if not rows:
            continue

        do_excel = [r for r in rows if r['fonte'] != 'sigmas']
        do_sigmas = [r for r in rows if r['fonte'] == 'sigmas']
        if do_excel:
            name = _export_original(planilha, do_excel, date_str)
            if name:
                exported.append(name)
        if do_sigmas:
            exported.append(_export_sigmas(planilha, do_sigmas, date_str))

    conn.close()
    return exported
