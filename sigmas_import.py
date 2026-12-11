"""Importação de bens do SIGMAS por ND (bens principais **e agregações**).

O admin escolhe uma Natureza de Despesa e clica em "Extrair do SIGMAS": o sistema
baixa o Relatório genérico do SIGMAS (sigmas_extracao.py) e grava os dados numa
cópia da PLANILHA MODELO em planilhas_sigmas/. A prévia e a importação leem essa
planilha. A importação só acrescenta: bens principais já cadastrados (mesmo NRP)
nunca são alterados, e agregações já cadastradas (mesmo NRP do bem principal +
material + marca + modelo, contando as repetidas) não são duplicadas.

Bens novos que caem num grupo que já existe (mesmo tipo+material+marca+modelo, a
chave da propagação de save_review) seguem as regras do sistema:
- grupo já avaliado em M1/M2 → recebe a mesma avaliação e vai para o mesmo servidor
  (pode ser desligado na prévia);
- grupo avaliado em M3 → fica pendente com o mesmo servidor (o valor do M3 depende
  do valor contábil e da data de tombamento de cada bem, então não é copiado);
- grupo pendente já distribuído → vai para o mesmo servidor;
- demais → ficam sem distribuição.

A API do SIGMAS (projeto api_sigmas) continua sendo usada pela M2 (acervo patrimonial).
"""

import os
from collections import Counter
from datetime import date

import requests

import database as db
import excel_loader
import sigmas_extracao as extracao
import vida_util

SIGMAS_API_URL = os.environ.get('SIGMAS_API_URL', 'http://127.0.0.1:8000').rstrip('/')
SITUACAO = extracao.SITUACAO
TIMEOUT = 120
PREVIA_LIMITE = 300   # registros listados na prévia (a lista completa está na planilha)

STATUS_LABELS = {
    'copiar_avaliacao': 'Recebe a avaliação já feita no grupo',
    'm3_pendente':      'Grupo avaliado em M3 — fica pendente com o mesmo servidor',
    'atribuir':         'Grupo já distribuído — vai para o mesmo servidor',
    'livre':            'Novo, sem distribuição',
}


class SigmasError(Exception):
    """Falha ao consultar o SIGMAS (mensagem pronta para o usuário)."""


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
    """'aaaa-mm-dd' (input type=date) -> date; vazio/inválido -> None (sem data de corte)."""
    try:
        return date.fromisoformat((value or '').strip())
    except ValueError:
        return None


def _limpa(texto):
    return ' '.join((texto or '').split()).upper()


def descricao_sugerida(nd):
    """Descrição da ND: a do agrupamento que já existe no sistema, senão a do nome da
    planilha Excel da ND, senão a da tabela de NDs (Configurações)."""
    for nome in (db.get_planilha_for_nd(nd), excel_loader.planilha_for_nd(nd)):
        if nome and ' - ' in nome:
            return _limpa(nome.split(' - ', 1)[1])
    cfg = next((r for r in vida_util.listar_nds() if r['nd'] == str(nd)), None)
    return _limpa(cfg['descricao']) if cfg else ''


def _descricao_excel(nd):
    arquivo = excel_loader.planilha_for_nd(nd)
    return _limpa(arquivo.split(' - ', 1)[1]) if arquivo and ' - ' in arquivo else ''


def nome_planilha(nd, descricao):
    """Planilha (agrupamento no dashboard) que receberá os bens da ND.

    Usa a que já agrupa a ND no sistema; senão, monta 'ND <nd> - <descrição>'. Se a
    descrição for a da planilha Excel da ND, usa o nome exato do arquivo, para que
    uma importação posterior da planilha caia no mesmo agrupamento."""
    existente = db.get_planilha_for_nd(nd)
    if existente:
        return existente
    descricao = _limpa(descricao)
    arquivo = excel_loader.planilha_for_nd(nd)
    if arquivo and descricao and descricao == _descricao_excel(nd):
        return arquivo
    return f'ND {nd} - {descricao}' if descricao else f'ND {nd}'


def listar_naturezas():
    """NDs da tabela de Configurações, com o que já existe no sistema e a última
    extração do SIGMAS de cada uma."""
    contagem = db.get_asset_count_by_nd_tipo()
    result = []
    for r in vida_util.listar_nds():
        nd = r['nd']
        c = contagem.get(nd, {})
        result.append({
            'nd': nd,
            'descricao': r['descricao'],
            'principais': c.get('principais', 0),
            'agregacoes': c.get('agregacoes', 0),
            'importados_sigmas': c.get('sigmas', 0),
            'planilha': db.get_planilha_for_nd(nd) if c else None,
            'extracao': extracao.ultima_extracao(nd),
        })
    return result


def extrair(nd, tombamento_ate=None):
    try:
        return extracao.extrair(nd, descricao_sugerida(nd), tombamento_ate)
    except extracao.ExtracaoError as e:
        raise SigmasError(str(e))


def resumo_exclusao(nd):
    """O que a exclusão da importação da ND apagaria (bens com fonte='sigmas')."""
    resumo = db.get_sigmas_import_summary(nd)
    resumo['nd'] = nd
    resumo['descricao'] = descricao_sugerida(nd)
    resumo['extracao'] = extracao.ultima_extracao(nd)
    return resumo


def excluir_importacao(nd, admin_id, justificativa=None, apagar_extracao=False):
    """Exclui os bens da ND importados do SIGMAS e, se pedido, a planilha extraída."""
    r = db.delete_sigmas_import(nd, admin_id, justificativa)
    r['extracao_apagada'] = extracao.excluir_extracao(nd) if apagar_extracao else False
    return r


def _extracao_ou_erro(nd):
    meta = extracao.ultima_extracao(nd)
    if not meta:
        raise SigmasError(f'Não há extração do SIGMAS para a ND {nd}. Clique em "Extrair do SIGMAS".')
    return meta


def ler_bens(meta):
    """Bens da planilha gerada pela extração (mesmo leitor das planilhas Excel)."""
    try:
        rows = excel_loader._rows_from_workbook(extracao.caminho_planilha(meta))
    except Exception as e:
        raise SigmasError(f'Não foi possível ler a planilha extraída do SIGMAS: {e}')
    return [excel_loader.row_to_asset(row) for _idx, row in rows]


def _chave_grupo(b):
    return (b.get('tipo') or '', b.get('material'), b.get('marca'), b.get('modelo'))


def classificar(bens, ctx, aplicar_avaliacoes=True):
    """Separa os bens em já existentes e novos, e define a ação de cada novo.

    Bem principal já existe se o NRP já está cadastrado como principal. Agregação já
    existe se há, no sistema, agregação com o mesmo NRP+material+marca+modelo — uma
    para cada repetida (o SIGMAS lista agregações iguais em linhas separadas)."""
    agregacoes = Counter(ctx['agregacoes'])
    existentes, novos = [], []
    for b in bens:
        if b.get('tipo'):
            chave = db.chave_agregacao(b)
            if agregacoes[chave] > 0:
                agregacoes[chave] -= 1
                existentes.append(b)
                continue
        elif b['nrp'] in ctx['nrps']:
            existentes.append(b)
            continue
        key = _chave_grupo(b)
        completo = all(key[1:])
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


def calcular_remocoes(nd, bens):
    """Bens da ND no sistema que não estão na extração (baixados ou com outra situação,
    tombados depois da data de corte, com a ND alterada etc.) e devem ser excluídos.

    Principal: NRP ausente da extração. Agregação: excedente da chave_agregacao em
    relação à extração (entre as repetidas, saem primeiro as não avaliadas e as mais
    recentes). Extração vazia não remove nada (proteção contra falha)."""
    if not bens:
        return []
    nrps = {b['nrp'] for b in bens if not b.get('tipo')}
    na_extracao = Counter(db.chave_agregacao(b) for b in bens if b.get('tipo'))
    sistema = db.get_assets_for_nd(nd)
    remover = [a for a in sistema if not a['tipo'] and a['nrp'] not in nrps]
    por_chave = {}
    for a in sistema:
        if a['tipo']:
            por_chave.setdefault(db.chave_agregacao(a), []).append(a)
    for chave, lista in por_chave.items():
        excesso = len(lista) - na_extracao[chave]
        if excesso > 0:
            lista.sort(key=lambda a: (a['avaliado'], -a['id']))
            remover.extend(lista[:excesso])
    remover.sort(key=lambda a: a['id'])
    return remover


def montar_previa(nd, aplicar_avaliacoes=True):
    meta = _extracao_ou_erro(nd)
    bens = ler_bens(meta)
    existentes, novos = classificar(bens, db.get_sigmas_context(), aplicar_avaliacoes)
    remover = calcular_remocoes(nd, bens)
    counts = {k: 0 for k in STATUS_LABELS}
    for n in novos:
        counts[n['status']] += 1
    return {
        'nd': str(nd),
        'extracao': meta,
        'total_sigmas': len(bens),
        'existentes': len(existentes),
        'existentes_lista': existentes[:PREVIA_LIMITE],
        'novos': novos,
        'novos_agregacoes': sum(1 for n in novos if n['bem'].get('tipo')),
        'counts': counts,
        'sem_grupo_completo': sum(1 for n in novos if not all(_chave_grupo(n['bem'])[1:])),
        'remover': remover,
        'remover_avaliados': sum(1 for a in remover if a['avaliado']),
        'planilha_existente': db.get_planilha_for_nd(nd),
        'descricao_sugerida': meta.get('descricao') or descricao_sugerida(nd),
    }


def importar(nd, descricao, aplicar_avaliacoes, admin_id):
    meta = _extracao_ou_erro(nd)
    bens = ler_bens(meta)
    _, novos = classificar(bens, db.get_sigmas_context(), aplicar_avaliacoes)
    planilha = nome_planilha(nd, descricao)
    corte = meta.get('tombamento_ate_dt')
    descricao_log = (f'ND {nd}, situação {SITUACAO}'
                     + (f', tombados até {corte.strftime("%d/%m/%Y")}' if corte else '')
                     + f', extração de {meta["extraido_em_dt"].strftime("%d/%m/%Y %H:%M")}')
    counts = db.insert_sigmas_assets(planilha, novos, admin_id, descricao_log,
                                     remover=calcular_remocoes(nd, bens))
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
