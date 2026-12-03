"""Importação de bens pela API do SIGMAS (projeto api_sigmas), selecionados por ND.

Alternativa às planilhas em planilhas_excel/: o admin escolhe uma Natureza de
Despesa, vê uma prévia e confirma. Só bens principais vêm do SIGMAS (a view não
tem as agregações, que continuam vindo das planilhas). Bens já cadastrados (mesmo
NRP de bem principal) nunca são alterados: a importação só acrescenta.

Bens novos que caem num grupo que já existe (mesmo material+marca+modelo, a chave
da propagação de save_review) seguem as regras do sistema:
- grupo já avaliado em M1/M2 → recebe a mesma avaliação e vai para o mesmo servidor
  (pode ser desligado na prévia);
- grupo avaliado em M3 → fica pendente com o mesmo servidor (o valor do M3 depende
  do valor contábil e da data de tombamento de cada bem, então não é copiado);
- grupo pendente já distribuído → vai para o mesmo servidor;
- demais → ficam sem distribuição.
"""

import os
from datetime import date

import requests

import database as db
import excel_loader

SIGMAS_API_URL = os.environ.get('SIGMAS_API_URL', 'http://127.0.0.1:8000').rstrip('/')
TOMBAMENTO_ATE_PADRAO = date(2022, 12, 31)
SITUACAO = 'REGULAR'
PAGE_SIZE = 5000
TIMEOUT = 120  # a primeira página de uma ND grande leva alguns segundos no SQL Server

STATUS_LABELS = {
    'copiar_avaliacao': 'Recebe a avaliação já feita no grupo',
    'm3_pendente':      'Grupo avaliado em M3 — fica pendente com o mesmo servidor',
    'atribuir':         'Grupo já distribuído — vai para o mesmo servidor',
    'livre':            'Novo, sem distribuição',
}


class SigmasError(Exception):
    """Falha ao consultar a API do SIGMAS (mensagem pronta para o usuário)."""


def _session():
    s = requests.Session()
    s.trust_env = False  # API interna: não passar pelo proxy corporativo
    return s


def _get(path, params):
    url = f'{SIGMAS_API_URL}{path}'
    try:
        resp = _session().get(url, params=params, timeout=TIMEOUT)
    except requests.ConnectionError:
        raise SigmasError(f'Não foi possível conectar à API do SIGMAS em {SIGMAS_API_URL}. '
                          'Verifique se ela está em execução.')
    except requests.Timeout:
        raise SigmasError('A API do SIGMAS demorou demais para responder. Tente novamente.')
    if resp.status_code != 200:
        try:
            detail = resp.json().get('detail')
        except ValueError:
            detail = None
        raise SigmasError(f'A API do SIGMAS retornou erro {resp.status_code}'
                          + (f': {detail}' if detail else '.'))
    return resp.json()


def parse_data(value):
    """'aaaa-mm-dd' (input type=date) -> date; vazio/inválido -> data padrão."""
    try:
        return date.fromisoformat((value or '').strip())
    except ValueError:
        return TOMBAMENTO_ATE_PADRAO


def listar_naturezas(tombamento_ate):
    """NDs do SIGMAS com contagem, cruzadas com o que já existe no sistema."""
    dados = _get('/reavaliacao/naturezas',
                 {'situacao': SITUACAO, 'tombamento_ate': tombamento_ate.isoformat()})
    locais = db.get_principal_count_by_nd()
    planilhas = {nd: db.get_planilha_for_nd(nd) for nd in locais}
    result = []
    for d in dados:
        nd = str(d['natureza_despesa'])
        result.append({
            'nd': nd,
            'total_sigmas': d['total'],
            'no_sistema': locais.get(nd, 0),
            'planilha': planilhas.get(nd),
        })
    return result


def buscar_bens(nd, tombamento_ate):
    """Todos os bens da ND (todas as páginas)."""
    bens, page = [], 1
    while True:
        dados = _get('/reavaliacao/bens', {
            'nd': nd, 'situacao': SITUACAO, 'tombamento_ate': tombamento_ate.isoformat(),
            'page': page, 'page_size': PAGE_SIZE,
        })
        bens.extend(dados['itens'])
        if not dados['itens'] or len(bens) >= dados['total']:
            return bens
        page += 1


def classificar(bens, ctx, aplicar_avaliacoes=True):
    """Separa os bens em já existentes e novos, e define a ação de cada novo."""
    existentes, novos = [], []
    for b in bens:
        if str(b['cod_nrp']) in ctx['nrps']:
            existentes.append(b)
            continue
        key = (b.get('material'), b.get('marca'), b.get('modelo'))
        completo = all(key)
        rev = ctx['reviewed'].get(key) if completo else None
        pend_user = ctx['pending_user'].get(key) if completo else None
        if rev and rev['metodologia'] != 'M3' and aplicar_avaliacoes:
            item = {'acao': 'copiar_avaliacao', 'status': 'copiar_avaliacao',
                    'origem_asset_id': rev['asset_id'], 'user_id': rev['user_id']}
        elif rev:
            item = {'acao': 'atribuir',
                    'status': 'm3_pendente' if rev['metodologia'] == 'M3' else 'atribuir',
                    'user_id': rev['user_id']}
        elif pend_user:
            item = {'acao': 'atribuir', 'status': 'atribuir', 'user_id': pend_user}
        else:
            item = {'acao': 'livre', 'status': 'livre', 'user_id': None}
        item['bem'] = b
        novos.append(item)
    return existentes, novos


def _limpa(texto):
    return ' '.join((texto or '').split()).upper()


def descricao_sugerida(nd):
    """Descrição da ND tirada do nome da planilha correspondente em planilhas_excel/."""
    arquivo = excel_loader.planilha_for_nd(nd)
    return _limpa(arquivo.split(' - ', 1)[1]) if arquivo and ' - ' in arquivo else ''


def nome_planilha(nd, descricao):
    """Planilha (agrupamento no dashboard) que receberá os bens da ND.

    Usa a que já agrupa a ND no sistema; senão, monta 'ND <nd> - <descrição>'. Se a
    descrição for a da planilha Excel da ND, usa o nome exato do arquivo, para que
    uma importação posterior da planilha (agregações) caia no mesmo agrupamento."""
    existente = db.get_planilha_for_nd(nd)
    if existente:
        return existente
    descricao = _limpa(descricao)
    arquivo = excel_loader.planilha_for_nd(nd)
    if arquivo and descricao and descricao == descricao_sugerida(nd):
        return arquivo
    return f'ND {nd} - {descricao}' if descricao else f'ND {nd}'


def montar_previa(nd, tombamento_ate, aplicar_avaliacoes=True):
    bens = buscar_bens(nd, tombamento_ate)
    existentes, novos = classificar(bens, db.get_sigmas_context(), aplicar_avaliacoes)
    nrps_api = {str(b['cod_nrp']) for b in bens}
    fora_sigmas = len(db.get_principal_nrps_for_nd(nd) - nrps_api)
    counts = {k: 0 for k in STATUS_LABELS}
    for n in novos:
        counts[n['status']] += 1
    return {
        'nd': str(nd),
        'tombamento_ate': tombamento_ate,
        'total_sigmas': len(bens),
        'existentes': len(existentes),
        'novos': novos,
        'counts': counts,
        'sem_grupo_completo': sum(1 for n in novos
                                  if not all((n['bem'].get('material'), n['bem'].get('marca'),
                                              n['bem'].get('modelo')))),
        'fora_sigmas': fora_sigmas,
        'planilha_existente': db.get_planilha_for_nd(nd),
        'descricao_sugerida': descricao_sugerida(nd),
    }


def importar(nd, tombamento_ate, descricao, aplicar_avaliacoes, admin_id):
    bens = buscar_bens(nd, tombamento_ate)
    _, novos = classificar(bens, db.get_sigmas_context(), aplicar_avaliacoes)
    planilha = nome_planilha(nd, descricao)
    counts = db.insert_sigmas_assets(
        planilha, novos, admin_id,
        f'ND {nd}, situação {SITUACAO}, tombados até {tombamento_ate.strftime("%d/%m/%Y")}')
    counts['planilha'] = planilha
    return counts


# ── M2 (acervo patrimonial): bens recentes semelhantes ao avaliado ───────────

def _nrp_int(nrp):
    s = str(nrp or '').strip()
    return int(s) if s.isdigit() else None


def buscar_similares(asset, tombamento_de):
    """Bens do SIGMAS (situação REGULAR, qualquer ND) tombados a partir de
    `tombamento_de` com o mesmo NOME de material (o código entre parênteses pode
    ser outro) e a mesma marca+modelo; sem nenhum, os do mesmo nome de material.
    Devolve o JSON da API: {criterio: 'exato'|'material'|'nenhum', total, itens}."""
    if not asset['material']:
        raise SigmasError('O bem não tem material para a consulta.')
    params = {'material': asset['material'], 'tombamento_de': tombamento_de.isoformat()}
    for campo in ('marca', 'modelo'):
        if asset[campo]:
            params[campo] = asset[campo]
    nrp = _nrp_int(asset['nrp'])
    if nrp is not None:
        params['excluir_nrp'] = nrp
    return _get('/reavaliacao/similares', params)
