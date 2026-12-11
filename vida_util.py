"""
Tabela de vida útil por Natureza de Despesa (ND) e cálculo de PUB/PVU.

A tabela fica no banco (`nd_config`) e é editada pelo admin em Configurações
(vida útil, valor residual e ativo). Na primeira inicialização ela é carregada do
arquivo "Tabela ND.xlsx" da raiz do projeto.

PUB (Período de Utilização do Bem – decorrido – anos):
    anos inteiros entre a data de tombamento e a data-base, limitado à vida útil
PVU (Período de Vida Útil – remanescente – anos):
    vida útil − PUB
FATOR PUB = PUB ÷ vida útil × 10, com arredondamento matemático (0 a 10)
FATOR PVU = 10 − FATOR PUB
FR (Fator de Reavaliação) = (4 × EC + 6 × FATOR PVU − 3 × FATOR PUB) / 100,
    com EC (Estado de Conservação) configurável por ND (padrão 8)
Ex.: computador, vida útil 5, 2 anos de uso: PUB 2, PVU 3, fatores 4 e 6,
    FR = (4×8 + 6×6 − 3×4)/100 = 0,56.
A data-base fica em `config` (chave `data_base`); vazia = data de hoje.
"""
import os
import re
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

import database as db

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TABELA_ND_XLSX = os.path.join(BASE_DIR, 'Tabela ND.xlsx')

FATOR_MAX = 10
EC_PADRAO = 8          # Estado de Conservação usado quando a ND não tem outro valor

# Nomes de ND que substituem o da "Tabela ND.xlsx"; os demais são só padronizados
# em maiúsculas
DESCRICOES_ND = {
    '44905249': 'EQUIPAMENTO E MATERIAL SIGILOSO E RESERVADO',
}


def padronizar_descricao(nd, descricao):
    """Nome da ND em maiúsculas (ou o definido em DESCRICOES_ND), sem espaços extras."""
    if nd in DESCRICOES_ND:
        return DESCRICOES_ND[nd]
    return ' '.join(str(descricao or '').split()).upper()


# ── Banco ───────────────────────────────────────────────────────────────────

def init_tables():
    conn = db.get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS nd_config (
            nd             TEXT PRIMARY KEY,
            descricao      TEXT,
            vida_util      INTEGER NOT NULL,
            valor_residual REAL,
            ativo          INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS config (
            chave TEXT PRIMARY KEY,
            valor TEXT
        );
    """)
    try:   # coluna acrescentada depois da criação da tabela
        conn.execute(f'ALTER TABLE nd_config ADD COLUMN ec INTEGER NOT NULL DEFAULT {EC_PADRAO}')
    except Exception:
        pass
    # Padroniza os nomes já gravados (maiúsculas + DESCRICOES_ND)
    for r in conn.execute('SELECT nd, descricao FROM nd_config').fetchall():
        nova = padronizar_descricao(r['nd'], r['descricao'])
        if nova != r['descricao']:
            conn.execute('UPDATE nd_config SET descricao = ? WHERE nd = ?', (nova, r['nd']))
    conn.commit()
    vazia = conn.execute('SELECT COUNT(*) FROM nd_config').fetchone()[0] == 0
    conn.close()
    if vazia and os.path.exists(TABELA_ND_XLSX):
        carregar_tabela_xlsx(TABELA_ND_XLSX)


def normalizar_nd(valor):
    """'44905245', 44905245, ' 44905245 ' -> '44905245'; sem dígitos -> None."""
    if valor is None:
        return None
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    s = re.sub(r'\D', '', str(valor))
    return s or None


def _sim_nao(valor):
    return 0 if str(valor or '').strip().lower() in ('não', 'nao', 'n', '0', 'false') else 1


def carregar_tabela_xlsx(caminho):
    """Lê a planilha (cabeçalho: Natureza de Despesa, Descrição, Vida Util,
    Valor Residual, Ativo) e insere as NDs que ainda não estão no banco."""
    import openpyxl
    wb = openpyxl.load_workbook(caminho, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    linhas = ws.iter_rows(values_only=True)
    cab = [str(c or '').strip().lower() for c in next(linhas)]

    def col(*nomes):
        for i, c in enumerate(cab):
            if any(n in c for n in nomes):
                return i
        raise ValueError(f'Coluna não encontrada em {os.path.basename(caminho)}: {nomes[0]}')

    i_nd, i_desc = col('natureza'), col('descri')
    i_vu, i_vr, i_at = col('vida'), col('residual'), col('ativo')
    registros = []
    for r in linhas:
        nd = normalizar_nd(r[i_nd] if len(r) > i_nd else None)
        if not nd or r[i_vu] in (None, ''):
            continue
        registros.append((nd, padronizar_descricao(nd, r[i_desc]), int(r[i_vu]),
                          float(r[i_vr]) if r[i_vr] not in (None, '') else None,
                          _sim_nao(r[i_at])))
    wb.close()
    conn = db.get_db()
    conn.executemany("""
        INSERT OR IGNORE INTO nd_config (nd, descricao, vida_util, valor_residual, ativo)
        VALUES (?, ?, ?, ?, ?)
    """, registros)
    conn.commit()
    conn.close()
    return len(registros)


def listar_nds():
    conn = db.get_db()
    rows = conn.execute('SELECT * FROM nd_config ORDER BY nd').fetchall()
    conn.close()
    return [dict(r) for r in rows]


def mapa_nds():
    """{nd: {'vida_util', 'ec'}} de todas as NDs (o campo Ativo é só informativo)."""
    return {r['nd']: {'vida_util': r['vida_util'], 'ec': r['ec']} for r in listar_nds()}


def salvar_nds(alteracoes):
    """alteracoes: {nd: {'vida_util': int, 'valor_residual': float|None, 'ativo': 0|1,
    'ec': float}}.
    Atualiza só o que mudou e devolve a lista de mudanças (texto) para o audit_log."""
    atuais = {r['nd']: r for r in listar_nds()}
    mudancas = []
    conn = db.get_db()
    for nd, novo in alteracoes.items():
        velho = atuais.get(nd)
        if not velho:
            continue
        difs = [f'{campo} {velho[campo]}→{novo[campo]}'
                for campo in ('vida_util', 'valor_residual', 'ativo', 'ec')
                if velho[campo] != novo[campo]]
        if difs:
            conn.execute("""
                UPDATE nd_config SET vida_util = ?, valor_residual = ?, ativo = ?, ec = ?
                WHERE nd = ?
            """, (novo['vida_util'], novo['valor_residual'], novo['ativo'], novo['ec'], nd))
            mudancas.append(f'ND {nd}: ' + ', '.join(difs))
    conn.commit()
    conn.close()
    return mudancas


def get_config(chave, padrao=None):
    conn = db.get_db()
    row = conn.execute('SELECT valor FROM config WHERE chave = ?', (chave,)).fetchone()
    conn.close()
    return row['valor'] if row and row['valor'] not in (None, '') else padrao


def set_config(chave, valor):
    conn = db.get_db()
    conn.execute("""
        INSERT INTO config (chave, valor) VALUES (?, ?)
        ON CONFLICT(chave) DO UPDATE SET valor = excluded.valor
    """, (chave, valor))
    conn.commit()
    conn.close()


def data_base_configurada():
    """Data-base gravada (date) ou None, quando o cálculo usa a data de hoje."""
    valor = get_config('data_base')
    try:
        return date.fromisoformat(valor) if valor else None
    except ValueError:
        return None


def data_base():
    return data_base_configurada() or date.today()


# ── Cálculo ─────────────────────────────────────────────────────────────────

def parse_data_br(texto):
    """'dd/mm/aaaa' (com espaços) -> date, ou None."""
    m = re.search(r'(\d{1,2})/(\d{1,2})/(\d{4})', str(texto or ''))
    if not m:
        return None
    try:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None


def anos_inteiros(inicio, fim):
    """Anos completos de `inicio` até `fim` (0 se fim < inicio)."""
    anos = fim.year - inicio.year - ((fim.month, fim.day) < (inicio.month, inicio.day))
    return max(0, anos)


def arredondar(valor):
    """Arredondamento matemático para inteiro (0,5 sobe). O round() do Python
    arredonda 0,5 para o par (2,5 -> 2), por isso não é usado."""
    return int(Decimal(str(valor)).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def calcular_periodos(data_tombamento, vida_util, base=None):
    """PUB, PVU e fatores de um bem. Devolve dict com as chaves pub, pvu,
    fator_pub e fator_pvu (None quando não dá para calcular):
      PUB       = anos inteiros do tombamento até a data-base, limitado à vida útil
      PVU       = vida útil − PUB
      FATOR PUB = PUB ÷ vida útil × 10, arredondado (0 a 10)
      FATOR PVU = 10 − FATOR PUB (os dois fatores somam sempre 10)
    Sem vida útil da ND, só o PUB (anos de uso, sem limite) é informado."""
    vazio = {'pub': None, 'pvu': None, 'fator_pub': None, 'fator_pvu': None}
    tomb = data_tombamento if isinstance(data_tombamento, date) \
        else parse_data_br(data_tombamento)
    if not tomb:
        return vazio
    anos = anos_inteiros(tomb, base or data_base())
    if not vida_util or vida_util <= 0:
        return {**vazio, 'pub': anos}
    pub = min(anos, vida_util)
    fator_pub = arredondar(pub * 10 / vida_util)
    return {'pub': pub, 'pvu': vida_util - pub,
            'fator_pub': fator_pub, 'fator_pvu': FATOR_MAX - fator_pub}


def calcular_fr(ec, fator_pvu, fator_pub):
    """FR = (4 × EC + 6 × FATOR PVU − 3 × FATOR PUB) / 100, com 2 casas decimais.
    None se faltar algum dos fatores."""
    if ec is None or fator_pvu is None or fator_pub is None:
        return None
    return round((4 * ec + 6 * fator_pvu - 3 * fator_pub) / 100, 2)


REFERENCIAS_COM_FR = ('novo_equivalente',)   # só preço de bem novo é ajustado pelo FR


def _arred_inteiro(valor):
    """=ARRED(valor;0): reais inteiros, sem centavos (0,50 sobe)."""
    return float(Decimal(str(valor)).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def calcular_vbr(vmb, fr, referencia):
    """VBR (Valor do Bem Reavaliado), sempre arredondado para reais inteiros
    (=ARRED(...;0), sem centavos):
    - preço de bem novo: ARRED(VMB × FR; 0);
    - bem usado (idêntico ou similar) ou sem referência (ex.: M3): ARRED(VMB; 0).
    Devolve (vbr, aplicou_fr); vbr None se faltar VMB ou, quando necessário, FR."""
    if vmb is None:
        return None, False
    if referencia not in REFERENCIAS_COM_FR:
        return _arred_inteiro(vmb), False
    if fr is None:
        return None, True
    return _arred_inteiro(Decimal(str(vmb)) * Decimal(str(fr))), True


# ── M2: data inicial da consulta ao acervo do SIGMAS ─────────────────────────

def portaria_titulo():
    """Título da portaria da comissão de reavaliação ('' se não informado)."""
    return get_config('portaria_titulo', '')


def processo_comissao():
    """Número do processo da comissão de reavaliação ('' se não informado)."""
    return get_config('processo_comissao', '')


def m2_tombamento_de_configurada():
    """Data gravada em Configurações (date) ou None (= últimos 12 meses)."""
    valor = get_config('m2_tombamento_de')
    try:
        return date.fromisoformat(valor) if valor else None
    except ValueError:
        return None


def um_ano_antes(d):
    try:
        return d.replace(year=d.year - 1)
    except ValueError:      # 29/02
        return d.replace(year=d.year - 1, day=28)


def m2_tombamento_de():
    """Só bens tombados a partir desta data entram na consulta do M2."""
    return m2_tombamento_de_configurada() or um_ano_antes(date.today())
