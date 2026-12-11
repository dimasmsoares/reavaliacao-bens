import os
from collections import Counter

import openpyxl
from database import get_db, chave_agregacao, get_agregacao_counts

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PLANILHAS_DIR = os.path.join(BASE_DIR, 'planilhas_excel')

# Colunas (índice 1-based conforme planilha)
COL_NATUREZA   = 1
COL_MATERIAL   = 2
COL_NRP        = 3
COL_TIPO       = 4
COL_MARCA      = 5
COL_MODELO     = 6
COL_DATA_TOMB  = 7
COL_VAL_CONT   = 8
COL_VAL_ATUAL  = 9


def _find_data_start(ws):
    """Detecta a primeira linha de dados buscando a linha de cabeçalho que contém 'NRP'."""
    for i, row in enumerate(ws.iter_rows(min_row=1, max_row=20, values_only=True), start=1):
        for cell in row:
            if cell is not None and 'NRP' in str(cell).upper():
                return i + 1  # dados começam na linha seguinte ao cabeçalho
    return 8  # fallback conservador


def _rows_from_workbook(path):
    """Abre o xlsx e retorna lista de tuplas (row_index, values_tuple)."""
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    ws = wb.active
    data_start = _find_data_start(ws)
    result = []
    for row_idx, row in enumerate(
        ws.iter_rows(min_row=data_start, values_only=True),
        start=data_start,
    ):
        nrp = _normalize(row[COL_NRP - 1])
        if not nrp:
            continue
        result.append((row_idx, row))
    wb.close()
    return result


def _normalize(v):
    """Converte valor de célula para string ou None."""
    if v is None:
        return None
    if hasattr(v, 'strftime'):
        return v.strftime('%d/%m/%Y')
    if isinstance(v, float):
        return str(int(v)) if v == int(v) else str(v)
    return str(v).strip() or None


def _to_float(v):
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def row_to_asset(row):
    """Linha da planilha (tupla de valores) -> dict com os campos do bem."""
    return {
        'natureza_despesa': _normalize(row[COL_NATUREZA - 1]),
        'material': _normalize(row[COL_MATERIAL - 1]),
        'nrp': _normalize(row[COL_NRP - 1]),
        'tipo': _normalize(row[COL_TIPO - 1]),
        'marca': _normalize(row[COL_MARCA - 1]),
        'modelo': _normalize(row[COL_MODELO - 1]),
        'data_tombamento': _normalize(row[COL_DATA_TOMB - 1]),
        'valor_contabil': _to_float(row[COL_VAL_CONT - 1]),
        'valor_atual': _to_float(row[COL_VAL_ATUAL - 1]),
    }


def _count_for_planilha(conn, planilha):
    """Bens que vieram desta planilha (os importados do SIGMAS para o mesmo
    agrupamento não contam: a planilha ainda pode trazer as agregações)."""
    return conn.execute(
        "SELECT COUNT(*) FROM assets WHERE planilha = ? AND fonte IS NULL", (planilha,)
    ).fetchone()[0]


def list_planilha_files():
    """Arquivos .xlsx de planilhas_excel/ (ignora os temporários '~$' do Excel)."""
    if not os.path.isdir(PLANILHAS_DIR):
        return []
    return sorted(f for f in os.listdir(PLANILHAS_DIR)
                  if f.lower().endswith('.xlsx') and not f.startswith('~$'))


def planilha_for_nd(nd):
    """Nome (sem extensão) da planilha de planilhas_excel/ da ND, ou None."""
    prefixo = f'ND {nd} '
    for fname in list_planilha_files():
        if fname.startswith(prefixo):
            return os.path.splitext(fname)[0]
    return None


def planilhas_status():
    """Situação de cada planilha: quantos bens dela já estão no sistema e quantos
    bens do SIGMAS estão no mesmo agrupamento."""
    conn = get_db()
    result = []
    for fname in list_planilha_files():
        planilha = os.path.splitext(fname)[0]
        path = os.path.join(PLANILHAS_DIR, fname)
        row = conn.execute("""
            SELECT SUM(CASE WHEN fonte IS NULL THEN 1 ELSE 0 END),
                   SUM(CASE WHEN fonte IS NULL AND tipo IS NOT NULL THEN 1 ELSE 0 END),
                   SUM(CASE WHEN fonte = 'sigmas' THEN 1 ELSE 0 END)
            FROM assets WHERE planilha = ?
        """, (planilha,)).fetchone()
        result.append({
            'arquivo': fname,
            'planilha': planilha,
            'tamanho_kb': os.path.getsize(path) // 1024,
            'importados': row[0] or 0,
            'agregacoes': row[1] or 0,
            'do_sigmas': row[2] or 0,
        })
    conn.close()
    return result


def load_excel_file(fname):
    """Importa uma planilha. Retorna {'status': 'ok'|'ja_importada'|'sem_dados'|'erro',
    'inseridos': n, 'ignorados': n, 'erro': msg}. Bens principais cujo NRP já
    existe (ex.: importado do SIGMAS) não são duplicados, nem as agregações já
    cadastradas (mesmo NRP+material+marca+modelo, uma por repetida)."""
    if fname not in list_planilha_files():
        return {'status': 'erro', 'inseridos': 0, 'ignorados': 0,
                'erro': 'Planilha não encontrada.'}
    path = os.path.join(PLANILHAS_DIR, fname)
    planilha = os.path.splitext(fname)[0]

    conn = get_db()
    ja = _count_for_planilha(conn, planilha) > 0
    conn.close()
    if ja:
        return {'status': 'ja_importada', 'inseridos': 0, 'ignorados': 0}

    # Lê o arquivo Excel (sem conexão de banco aberta)
    try:
        rows = _rows_from_workbook(path)
    except Exception as e:
        return {'status': 'erro', 'inseridos': 0, 'ignorados': 0, 'erro': str(e)}
    if not rows:
        return {'status': 'sem_dados', 'inseridos': 0, 'ignorados': 0}

    conn = get_db()
    principal_nrps = {r[0] for r in conn.execute(
        "SELECT nrp FROM assets WHERE tipo IS NULL")}
    # agregações já cadastradas (ex.: extraídas do SIGMAS), uma por repetida
    agregacoes = Counter(get_agregacao_counts(conn))
    count_file = ignorados = 0
    for row_idx, row in rows:
        b = row_to_asset(row)
        if b['tipo'] is None and b['nrp'] in principal_nrps:
            ignorados += 1
            continue
        if b['tipo'] is not None and agregacoes[chave_agregacao(b)] > 0:
            agregacoes[chave_agregacao(b)] -= 1
            ignorados += 1
            continue
        conn.execute("""
            INSERT OR IGNORE INTO assets
                (planilha, row_index, natureza_despesa, material, nrp, tipo,
                 marca, modelo, data_tombamento, valor_contabil, valor_atual)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (planilha, row_idx, b['natureza_despesa'], b['material'], b['nrp'], b['tipo'],
              b['marca'], b['modelo'], b['data_tombamento'], b['valor_contabil'],
              b['valor_atual']))
        count_file += 1
    conn.commit()
    conn.close()
    return {'status': 'ok', 'inseridos': count_file, 'ignorados': ignorados}


def load_excel_files():
    """
    Importa todas as planilhas ainda não importadas.
    Idempotente por planilha: planilhas já importadas são ignoradas.
    Retorna (total de bens inseridos, {arquivo: resultado}).
    """
    total, results = 0, {}
    for fname in list_planilha_files():
        r = load_excel_file(fname)
        results[fname] = r
        total += r['inseridos']
        if r['status'] == 'ok':
            print(f"  {fname}: {r['inseridos']} bens")
        elif r['status'] == 'erro':
            print(f"Erro ao ler {fname}: {r.get('erro')}")
        elif r['status'] == 'sem_dados':
            print(f"  {fname}: sem dados")
    if total:
        print(f"Importação concluída: {total} bens carregados.")
    return total, results
