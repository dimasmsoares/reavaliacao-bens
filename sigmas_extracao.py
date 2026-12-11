"""Extração de bens do SIGMAS pelo "Relatório genérico" do Patrimônio.

A API do SIGMAS (projeto api_sigmas) só traz os bens principais. Para trazer também
as agregações, o sistema faz o mesmo caminho que o usuário faria no navegador
(gravação em gravacao_rel_extracao_bens.json):

  Patrimônio > Relatórios > Relatório genérico, com os campos
  Natureza de Despesa (= ND), NRP, Material, Marca, Modelo, Situação do Bem (= REGULAR),
  Data de Tombamento, Valor Contabil e Valor Atualizado do Bem,
  marcando "Em Excel" e clicando em "Bens com Agregações".

O SIGMAS devolve um "Generico.xls", que na verdade é uma tabela HTML (Windows-1252).
Os dados dela são transferidos para uma cópia da "PLANILHA MODELO.xlsx" (mesmo layout
das planilhas de planilhas_excel/), gravada em planilhas_sigmas/.

O navegador é o Microsoft Edge já instalado (Playwright, sem janela). O SIGMAS usa o
login integrado do Windows: o acesso é feito com o usuário do Windows que executa o
sistema, que precisa ter acesso ao relatório.

Configuração (variáveis de ambiente):
  SIGMAS_WEB_URL     endereço do SIGMAS (padrão https://sigmas-pro.camara.gov.br)
  SIGMAS_BROWSER     canal do navegador (padrão "msedge"; "chrome" também serve)
"""
import html
import json
import os
import re
import shutil
import tempfile
import threading
from copy import copy
from datetime import date, datetime
from urllib.parse import urlsplit

import openpyxl

import vida_util

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODELO_PATH = os.path.join(BASE_DIR, 'PLANILHA MODELO.xlsx')
SAIDA_DIR = os.path.join(BASE_DIR, 'planilhas_sigmas')

SIGMAS_WEB_URL = os.environ.get('SIGMAS_WEB_URL', 'https://sigmas-pro.camara.gov.br').rstrip('/')
BROWSER_CHANNEL = os.environ.get('SIGMAS_BROWSER', 'msedge')
RELATORIO_PATH = '/DemapGeral/Patrimonio/PatrimonioSuperConsulta.asp'
SITUACAO = 'REGULAR'
SITUACAO_COD = '1'

TIMEOUT_PAGINA_MS = 60_000
TIMEOUT_DOWNLOAD_MS = 15 * 60_000   # NDs grandes demoram para o SIGMAS montar o relatório

# Campos do relatório, na ordem da gravação: (código no SIGMAS, nome em "Campos:").
CAMPOS = [
    ('16', 'Natureza de Despesa'),
    ('1', 'NRP'),
    ('5', 'Material'),
    ('12', 'Marca'),
    ('13', 'Modelo'),
    ('11', 'Situação do Bem'),
    ('6', 'Data de Tombamento'),
    ('50', 'Valor Contabil'),
    ('61', 'Valor Atual'),
]

# Colunas do relatório (cabeçalho do HTML) -> chave interna
COLUNAS_RELATORIO = {
    'Natureza de Despesa': 'natureza_despesa',
    'NRP': 'nrp',
    'TIPO': 'tipo',
    'Material': 'material',
    'Marca': 'marca',
    'Modelo': 'modelo',
    'Situação do Bem': 'situacao',
    'Data de Tombamento': 'data_tombamento',
    'Valor Contabil': 'valor_contabil',
    'Valor Atual': 'valor_atual',
}

# Layout da PLANILHA MODELO
LINHA_CABECALHO = 7
LINHA_DADOS = 8
N_COLUNAS = 18
FORMATO_MOEDA = '"R$"\\ #,##0.00'

_lock = threading.Lock()   # uma extração por vez (cada uma abre um navegador)


class ExtracaoError(Exception):
    """Falha na extração (mensagem pronta para o usuário)."""


# ── Download do relatório ────────────────────────────────────────────────────

def _host():
    return urlsplit(SIGMAS_WEB_URL).hostname or ''


def baixar_relatorio(nd, destino):
    """Abre o Relatório genérico do SIGMAS, monta a consulta da ND e baixa o
    relatório em Excel com as agregações. Grava em `destino` e devolve o caminho."""
    from playwright.sync_api import sync_playwright, Error as PWError, \
        TimeoutError as PWTimeout

    nd = str(nd)
    if not _lock.acquire(blocking=False):
        raise ExtracaoError('Já há uma extração do SIGMAS em andamento. Aguarde e tente novamente.')
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(
                    channel=BROWSER_CHANNEL, headless=True,
                    # login integrado do Windows (Negotiate/NTLM) no SIGMAS
                    args=[f'--auth-server-allowlist={_host()}'])
            except PWError as e:
                raise ExtracaoError(f'Não foi possível abrir o navegador ({BROWSER_CHANNEL}): {e}')
            try:
                ctx = browser.new_context(accept_downloads=True)
                page = ctx.new_page()
                page.set_default_timeout(TIMEOUT_PAGINA_MS)
                resp = page.goto(SIGMAS_WEB_URL + RELATORIO_PATH)
                if resp is None or resp.status != 200:
                    status = resp.status if resp else 'sem resposta'
                    raise ExtracaoError(
                        f'O SIGMAS não abriu o Relatório genérico (HTTP {status}). '
                        'Verifique se o usuário do Windows que executa o sistema tem acesso.')

                def incluir_campo(codigo, preencher=None):
                    page.locator('select[name=consulta]').select_option(codigo)
                    page.evaluate('processCombo(document.form1.consulta)')
                    page.wait_for_function(
                        """cod => {
                            const f = document.getElementById('superFrame');
                            const d = f && f.contentDocument;
                            return f.contentWindow.location.href.endsWith('id=' + cod)
                                && d && d.readyState === 'complete'
                                && d.querySelector('input[name=btn2]');
                        }""", arg=codigo)
                    frame = page.frame(name='superFrame')
                    if preencher:
                        preencher(frame)
                    frame.locator('input[name=btn2]').click()
                    page.wait_for_load_state()

                for codigo, _nome in CAMPOS:
                    preencher = None
                    if codigo == '16':
                        preencher = lambda f: f.locator('input[name=val1]').fill(nd)
                    elif codigo == '11':
                        preencher = lambda f: f.locator('select[name=val1]').select_option(SITUACAO_COD)
                    incluir_campo(codigo, preencher)

                # confere a consulta montada antes de pedir o relatório
                page.wait_for_function(
                    "n => document.getElementById('superDiv1').innerText.includes(n)",
                    arg=CAMPOS[-1][1])
                campos = page.locator('#superDiv1').inner_text()
                consulta = page.locator('#superDiv2').inner_text()
                faltando = [nome for _c, nome in CAMPOS if nome not in campos]
                if faltando or f'= {nd}' not in consulta or SITUACAO not in consulta:
                    raise ExtracaoError('Não foi possível montar a consulta no SIGMAS '
                                        f'(campos: {campos.strip()}; consulta: {consulta.strip()}).')

                page.locator('input[name=excel]').check()
                # o formulário abre o resultado em outra janela; no mesmo lugar o
                # download fica associado a esta página
                page.evaluate("document.form1.target = '_self'")
                with page.expect_download(timeout=TIMEOUT_DOWNLOAD_MS) as info:
                    page.locator('input[name=agregacao]').click()
                download = info.value
                if download.failure():
                    raise ExtracaoError(f'Falha no download do relatório: {download.failure()}')
                download.save_as(destino)
                return destino
            except PWTimeout:
                raise ExtracaoError('O SIGMAS demorou demais para responder. Tente novamente.')
            except PWError as e:
                raise ExtracaoError(f'Erro ao navegar no SIGMAS: {e}')
            finally:
                browser.close()
    finally:
        _lock.release()


# ── Leitura do relatório (HTML com extensão .xls) ────────────────────────────

def _texto(celula):
    t = html.unescape(re.sub(r'<[^>]+>', '', celula))
    return ' '.join(t.replace('\xa0', ' ').split())


def _valor_br(texto):
    """'1.234,56' -> 1234.56; vazio -> None."""
    t = (texto or '').replace('.', '').replace(',', '.').strip()
    if not t:
        return None
    try:
        return float(t)
    except ValueError:
        return None


def ler_relatorio(caminho):
    """Lê o Generico.xls do SIGMAS. Devolve {'servidor', 'ponto', 'registros', 'linhas'},
    com uma linha (dict) por registro, na ordem do relatório."""
    with open(caminho, 'rb') as f:
        bruto = f.read()
    conteudo = bruto.decode('cp1252', errors='replace')

    m = re.search(r'Servidor:\s*<font[^>]*>(.*?)</font>\s*-\s*Ponto:\s*<font[^>]*>(.*?)</font>',
                  conteudo, re.S | re.I)
    servidor, ponto = (_texto(m.group(1)), _texto(m.group(2))) if m else ('', '')
    m = re.search(r'id="recordcount">\s*(\d+)', conteudo)
    registros = int(m.group(1)) if m else None

    m = re.search(r'<thead>(.*?)</thead>', conteudo, re.S | re.I)
    if not m:
        raise ExtracaoError('O arquivo baixado do SIGMAS não tem a tabela do relatório.')
    cabecalho = [_texto(c) for c in re.findall(r'<td[^>]*>(.*?)</td>', m.group(1), re.S | re.I)]
    faltando = [c for c in COLUNAS_RELATORIO if c not in cabecalho]
    if faltando:
        raise ExtracaoError('O relatório do SIGMAS veio sem as colunas: ' + ', '.join(faltando))
    indice = {COLUNAS_RELATORIO[c]: cabecalho.index(c) for c in COLUNAS_RELATORIO}

    corpo = conteudo[m.end():]
    linhas = []
    for tr in re.findall(r'<tr>(.*?)</tr>', corpo, re.S | re.I):
        cels = [_texto(c) for c in re.findall(r'<td[^>]*>(.*?)</td>', tr, re.S | re.I)]
        if len(cels) != len(cabecalho):
            continue  # tabelas de totais no fim do relatório
        item = {k: (cels[i] or None) for k, i in indice.items()}
        if not item['nrp']:
            continue
        item['valor_contabil'] = _valor_br(item['valor_contabil'])
        item['valor_atual'] = _valor_br(item['valor_atual'])
        linhas.append(item)

    if registros is not None and registros != len(linhas):
        raise ExtracaoError(f'O relatório do SIGMAS informa {registros} registro(s), '
                            f'mas foram lidos {len(linhas)}. Tente extrair de novo.')
    return {'servidor': servidor, 'ponto': ponto, 'registros': len(linhas), 'linhas': linhas}


def filtrar_tombamento(linhas, tombamento_ate):
    """Mantém as linhas tombadas até a data (inclusive). Sem data, todas."""
    if not tombamento_ate:
        return linhas
    result = []
    for ln in linhas:
        d = vida_util.parse_data_br(ln['data_tombamento'])
        if d is None or d <= tombamento_ate:
            result.append(ln)
    return result


# ── Planilha no modelo ───────────────────────────────────────────────────────

def nome_arquivo(nd, descricao):
    desc = re.sub(r'[\\/:*?"<>|]+', '_', ' '.join((descricao or '').split()).upper()).strip(' ._')
    return f'ND {nd} - {desc}.xlsx' if desc else f'ND {nd}.xlsx'


def gerar_planilha(nd, descricao, linhas, servidor, ponto, destino, emissao=None):
    """Copia a PLANILHA MODELO e preenche o cabeçalho e uma linha por registro.

    Colunas A–I e R vêm do SIGMAS; K (EC) é o da ND em Configurações; L–O (PUB, Fator
    PUB, PVU, Fator PVU) são calculados como na tela Planilhas; P é a fórmula do FR;
    J (VMB) e Q (VBR) ficam em branco. A última linha tem os totais."""
    if not os.path.exists(MODELO_PATH):
        raise ExtracaoError('Arquivo "PLANILHA MODELO.xlsx" não encontrado na pasta do sistema.')
    emissao = emissao or date.today()
    portaria = vida_util.portaria_titulo().upper()
    processo = vida_util.processo_comissao()
    nd_cfg = vida_util.mapa_nds().get(str(nd), {})
    vu = nd_cfg.get('vida_util')
    ec = nd_cfg.get('ec')
    ec = vida_util.EC_PADRAO if ec is None else ec
    base = vida_util.data_base()

    wb = openpyxl.load_workbook(MODELO_PATH)
    ws = wb.active

    # estilos da linha de dados e da linha de total do modelo
    estilo_dado = [copy(ws.cell(LINHA_DADOS, c)._style) for c in range(1, N_COLUNAS + 1)]
    linha_total_modelo = next(
        (r for r in range(LINHA_DADOS, ws.max_row + 1)
         if str(ws.cell(r, 1).value or '').strip().upper().startswith('TOTAL')), ws.max_row)
    estilo_total = [copy(ws.cell(linha_total_modelo, c)._style) for c in range(1, N_COLUNAS + 1)]
    altura_dado = ws.row_dimensions[LINHA_DADOS].height
    altura_total = ws.row_dimensions[linha_total_modelo].height

    # cabeçalho (linhas 1–6): troca os marcadores entre colchetes
    trocas = {
        '[NUMERO PORTARIA]': '', '[DATA PORTARIA]': f'  /  /{emissao.year}',
        '[NOME_SERVIDOR]': servidor or '', '[PONTO_SERVIDOR]': ponto or '',
        '[ND]': str(nd), '[DESCRIÇÃO ND]': ' '.join((descricao or '').split()).upper(),
        '[QUANT]': str(len(linhas)), '[DD/MM/AAAA]': emissao.strftime('%d/%m/%Y'),
    }
    for r in range(1, LINHA_CABECALHO):
        cel = ws.cell(r, 1)
        if isinstance(cel.value, str):
            texto = cel.value
            if '[NUMERO PORTARIA]' in texto:
                # título da portaria e processo informados em Configurações
                if portaria:
                    texto = re.sub(r'PORTARIA\s.*?\[DATA PORTARIA\]', lambda _: portaria, texto)
                if processo:
                    texto = f'{texto.rstrip()} - PROCESSO Nº {processo}'
            for k, v in trocas.items():
                texto = texto.replace(k, v)
            cel.value = texto

    # remove as linhas de exemplo e o total do modelo
    for rng in list(ws.merged_cells.ranges):
        if rng.min_row >= LINHA_DADOS:
            ws.unmerge_cells(str(rng))
    ws.delete_rows(LINHA_DADOS, ws.max_row - LINHA_DADOS + 1)

    r = LINHA_DADOS
    for ln in linhas:
        nrp = ln['nrp']
        per = vida_util.calcular_periodos(ln['data_tombamento'], vu, base)
        valores = {
            1: ln['natureza_despesa'], 2: ln['material'],
            3: int(nrp) if nrp.isdigit() else nrp,
            4: ln['tipo'], 5: ln['marca'], 6: ln['modelo'], 7: ln['data_tombamento'],
            8: ln['valor_contabil'], 9: ln['valor_atual'],
            11: ec, 12: per['pub'], 13: per['fator_pub'], 14: per['pvu'], 15: per['fator_pvu'],
            16: f'=(4*K{r}+6*O{r}-3*M{r})/100',
            18: ln['situacao'],
        }
        for c in range(1, N_COLUNAS + 1):
            cel = ws.cell(r, c)
            cel._style = copy(estilo_dado[c - 1])
            v = valores.get(c)
            if v is not None:
                cel.value = v
        if altura_dado:
            ws.row_dimensions[r].height = altura_dado
        r += 1

    # linha de total
    ultima = r - 1
    for c in range(1, N_COLUNAS + 1):
        ws.cell(r, c)._style = copy(estilo_total[c - 1])
    ws.cell(r, 1).value = 'TOTAL'
    if linhas:
        for c in ('H', 'I', 'Q'):
            ws[f'{c}{r}'] = f'=SUM({c}{LINHA_DADOS}:{c}{ultima})'
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=7)
    if altura_total:
        ws.row_dimensions[r].height = altura_total

    ws.auto_filter.ref = f'A{LINHA_CABECALHO}:R{max(ultima, LINHA_CABECALHO)}'
    wb.save(destino)
    wb.close()
    return destino


# ── Extrações gravadas (planilhas_sigmas/) ───────────────────────────────────

def _meta_path(nd):
    return os.path.join(SAIDA_DIR, f'ND {nd}.json')


def ultima_extracao(nd):
    """Dados da última extração da ND ({nd, arquivo, extraido_em, ...}) ou None,
    se não houver ou se a planilha tiver sido apagada."""
    try:
        with open(_meta_path(nd), encoding='utf-8') as f:
            meta = json.load(f)
    except (OSError, ValueError):
        return None
    if not os.path.exists(os.path.join(SAIDA_DIR, meta.get('arquivo', ''))):
        return None
    meta['extraido_em_dt'] = datetime.fromisoformat(meta['extraido_em'])
    meta['tombamento_ate_dt'] = (date.fromisoformat(meta['tombamento_ate'])
                                 if meta.get('tombamento_ate') else None)
    return meta


def excluir_extracao(nd):
    """Apaga a planilha extraída da ND e os metadados. True se havia extração."""
    meta = ultima_extracao(nd)
    if meta:
        try:
            os.remove(caminho_planilha(meta))
        except OSError:
            pass
    try:
        os.remove(_meta_path(nd))
    except OSError:
        return bool(meta)
    return True


def caminho_planilha(meta):
    return os.path.join(SAIDA_DIR, meta['arquivo'])


def extrair(nd, descricao, tombamento_ate=None):
    """Baixa o relatório da ND no SIGMAS, gera a planilha no modelo em planilhas_sigmas/
    (substituindo a extração anterior da ND) e devolve os dados da extração."""
    nd = str(nd)
    os.makedirs(SAIDA_DIR, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix='sigmas_')
    try:
        bruto = baixar_relatorio(nd, os.path.join(tmp, 'Generico.xls'))
        rel = ler_relatorio(bruto)
        linhas = filtrar_tombamento(rel['linhas'], tombamento_ate)
        if any(ln['natureza_despesa'] != nd for ln in linhas):
            raise ExtracaoError(f'O relatório do SIGMAS trouxe bens de outra ND que não a {nd}.')

        arquivo = nome_arquivo(nd, descricao)
        provisorio = os.path.join(tmp, arquivo)
        gerar_planilha(nd, descricao, linhas, rel['servidor'], rel['ponto'], provisorio)

        anterior = ultima_extracao(nd)
        destino = os.path.join(SAIDA_DIR, arquivo)
        shutil.move(provisorio, destino)
        if anterior and anterior['arquivo'] != arquivo:
            try:
                os.remove(os.path.join(SAIDA_DIR, anterior['arquivo']))
            except OSError:
                pass
        meta = {
            'nd': nd,
            'descricao': ' '.join((descricao or '').split()).upper(),
            'arquivo': arquivo,
            'extraido_em': datetime.now().isoformat(timespec='seconds'),
            'servidor': rel['servidor'],
            'ponto': rel['ponto'],
            'tombamento_ate': tombamento_ate.isoformat() if tombamento_ate else None,
            'registros_sigmas': rel['registros'],
            'total': len(linhas),
            'agregacoes': sum(1 for ln in linhas if ln['tipo']),
        }
        with open(_meta_path(nd), 'w', encoding='utf-8') as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        return ultima_extracao(nd)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
