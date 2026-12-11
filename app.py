import os
import re
import json
import base64
import functools
from datetime import datetime, date
from flask import (Flask, render_template, request, session, redirect,
                   url_for, flash, jsonify, send_from_directory, send_file, abort)
from werkzeug.security import generate_password_hash, check_password_hash
from PIL import Image
import io
import requests as http_requests
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

import database as db
import excel_loader
from excel_exporter import export_all
from pdf_report import generate_pdf_report, REFERENCIA_PRECO_LABELS, METODOLOGIA_LABELS
from backup import run_backup
import offline_package as offline
import sigmas_import as sigmas
import web_print
import vida_util

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SCREENSHOTS_DIR = os.path.join(BASE_DIR, 'screenshots')

app = Flask(__name__)
app.secret_key = 'reavaliacao-bens-camara-2024-chave-secreta'
# Limite global alto só por causa da importação offline (zip com prints); as
# demais rotas continuam limitadas a 20 MB em limit_upload_size().
app.config['MAX_CONTENT_LENGTH'] = 1024 * 1024 * 1024  # 1 GB
DEFAULT_UPLOAD_LIMIT = 20 * 1024 * 1024
LARGE_UPLOAD_ENDPOINTS = {'offline_importar'}
app.jinja_env.globals['REFERENCIA_PRECO_LABELS'] = REFERENCIA_PRECO_LABELS


# ── Filtros de template ──────────────────────────────────────────────────────

@app.template_filter('strip_codigo')
def strip_codigo_filter(material):
    if not material:
        return ''
    return re.sub(r'\s*\(\d+\)\s*$', '', material).strip()


@app.template_filter('brl')
def brl_filter(value):
    if value is None:
        return 'N/D'
    return f"R$ {value:,.2f}".replace(',', 'X').replace('.', ',').replace('X', '.')


@app.template_filter('planilha_curta')
def planilha_curta_filter(planilha):
    if ' - ' in planilha:
        return planilha.split(' - ', 1)[1]
    return planilha


@app.before_request
def limit_upload_size():
    if (request.content_length or 0) > DEFAULT_UPLOAD_LIMIT \
            and request.endpoint not in LARGE_UPLOAD_ENDPOINTS:
        abort(413)


@app.errorhandler(413)
def request_too_large(_e):
    flash('Arquivo grande demais para envio.', 'danger')
    return redirect(request.referrer or url_for('index'))


@app.template_filter('data_br')
def data_br_filter(value, utc=True, so_data=False):
    """'2026-10-15T13:50:21' -> '15/10/2026 10:50' (com hora, se houver).
    Horários do banco são gravados em UTC e convertidos para o horário local;
    use utc=False para valores já em hora local (ex.: gerado_em do pacote offline).
    so_data=True mostra só a data (já convertida)."""
    if not value:
        return '—'
    if utc and re.match(r'\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}', str(value)):
        local = db.utc_para_local(value)
        if local:
            return local.strftime('%d/%m/%Y' if so_data else '%d/%m/%Y %H:%M')
    m = re.match(r'(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}:\d{2}))?', str(value))
    if not m:
        return value
    y, mo, d, hm = m.groups()
    return f'{d}/{mo}/{y}' + (f' {hm}' if hm and not so_data else '')


# ── Decoradores de autenticação ──────────────────────────────────────────────

def login_required(f):
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return wrapper


def admin_required(f):
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login'))
        if session.get('role') != 'admin':
            flash('Acesso restrito ao administrador.', 'danger')
            return redirect(url_for('index'))
        return f(*args, **kwargs)
    return wrapper


# ── Raiz ────────────────────────────────────────────────────────────────────

@app.route('/')
def index():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    if session.get('role') == 'admin':
        return redirect(url_for('admin_dashboard'))
    return redirect(url_for('avaliar'))


# ── Autenticação ─────────────────────────────────────────────────────────────

@app.route('/login', methods=['GET', 'POST'])
def login():
    if 'user_id' in session:
        return redirect(url_for('index'))
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        password = request.form.get('password', '')
        user = db.get_user_by_name(name)
        if user and check_password_hash(user['password'], password):
            session['user_id'] = user['id']
            session['user_name'] = user['name']
            session['role'] = user['role']
            return redirect(url_for('index'))
        flash('Usuário ou senha inválidos.', 'danger')
    return render_template('login.html')


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


# ── Admin — Dashboard ────────────────────────────────────────────────────────

@app.route('/admin')
@admin_required
def admin_dashboard():
    progress = db.get_global_progress()
    users_progress = db.get_all_users_progress()
    planilha_progress = db.get_progress_by_planilha()
    unique_counts = db.get_unique_count_by_planilha()
    return render_template('admin/dashboard.html',
                           progress=progress,
                           users_progress=users_progress,
                           planilha_progress=planilha_progress,
                           unique_counts=unique_counts)


PLANILHA_PAGE_SIZE = 200


@app.route('/admin/planilhas')
@admin_required
def admin_planilhas():
    """Tabela de uma planilha com os valores de avaliação já registrados."""
    planilhas = db.get_distinct_planilhas()
    nome = request.args.get('nome') or (planilhas[0] if planilhas else None)
    if nome and nome not in planilhas:
        flash('Planilha não encontrada.', 'warning')
        return redirect(url_for('admin_planilhas'))
    status = request.args.get('status', 'todos')
    if status not in ('todos', 'avaliados', 'pendentes'):
        status = 'todos'
    busca = request.args.get('q', '').strip()
    try:
        page = max(1, int(request.args.get('page', 1)))
    except ValueError:
        page = 1
    linhas, resumo = [], {'total': 0, 'avaliados': 0, 'soma_contabil': 0, 'avaliados_vbr': []}
    if nome:
        linhas, resumo = db.get_planilha_table(nome, status, busca,
                                               limit=PLANILHA_PAGE_SIZE,
                                               offset=(page - 1) * PLANILHA_PAGE_SIZE)
    paginas = max(1, -(-resumo['total'] // PLANILHA_PAGE_SIZE))
    if page > paginas:
        return redirect(url_for('admin_planilhas', nome=nome, status=status,
                                q=busca or None, page=paginas))
    # PUB/PVU, fatores e FR calculados pela tabela de NDs (Configurações)
    nds = vida_util.mapa_nds()
    base = vida_util.data_base()
    for l in linhas:
        cfg = nds.get(vida_util.normalizar_nd(l['natureza_despesa'])) or {}
        vu = cfg.get('vida_util')
        l['vida_util'] = vu
        l['ec'] = cfg.get('ec', vida_util.EC_PADRAO)
        l.update(vida_util.calcular_periodos(l['data_tombamento'], vu, base))
        l['fr'] = vida_util.calcular_fr(l['ec'], l['fator_pvu'], l['fator_pub'])
        l['vbr'], l['vbr_com_fr'] = vida_util.calcular_vbr(l['valor_mercado'], l['fr'],
                                                           l['referencia_preco'])
    # Soma do VBR de todos os avaliados do filtro (não só da página)
    soma_vbr, sem_vbr = 0.0, 0
    for a in resumo.pop('avaliados_vbr'):
        cfg = nds.get(vida_util.normalizar_nd(a['natureza_despesa'])) or {}
        p = vida_util.calcular_periodos(a['data_tombamento'], cfg.get('vida_util'), base)
        fr = vida_util.calcular_fr(cfg.get('ec', vida_util.EC_PADRAO), p['fator_pvu'], p['fator_pub'])
        vbr, _ = vida_util.calcular_vbr(a['valor_mercado'], fr, a['referencia_preco'])
        if vbr is None:
            sem_vbr += 1
        else:
            soma_vbr += vbr
    resumo['soma_vbr'], resumo['sem_vbr'] = soma_vbr, sem_vbr
    return render_template('admin/planilhas.html',
                           planilhas=planilhas, nome=nome, status=status, busca=busca,
                           page=page, paginas=paginas,
                           linhas=linhas, resumo=resumo,
                           data_base=base,
                           metodologia_labels=METODOLOGIA_LABELS)


# ── Admin — Configurações ────────────────────────────────────────────────────

@app.route('/admin/configuracoes', methods=['GET', 'POST'])
@admin_required
def admin_configuracoes():
    """Tabela de NDs (vida útil, EC, valor residual e ativo editáveis)
    e data-base usada no cálculo de PUB/PVU."""
    nds = vida_util.listar_nds()
    if request.method == 'POST':
        erros, alteracoes = [], {}
        for r in nds:
            nd = r['nd']
            try:
                vu = int(request.form.get(f'vida_util_{nd}', '').strip())
                if not 1 <= vu <= 100:
                    raise ValueError
            except ValueError:
                erros.append(f'ND {nd}: vida útil deve ser um número inteiro de 1 a 100.')
                continue
            vr_txt = request.form.get(f'valor_residual_{nd}', '').strip().replace(',', '.')
            try:
                vr = float(vr_txt) if vr_txt else None
                if vr is not None and not 0 <= vr <= 100:
                    raise ValueError
            except ValueError:
                erros.append(f'ND {nd}: valor residual deve ser um número de 0 a 100.')
                continue
            try:
                ec = int(request.form.get(f'ec_{nd}', '').strip())
                if not 0 <= ec <= 10:
                    raise ValueError
            except ValueError:
                erros.append(f'ND {nd}: EC deve ser um número inteiro de 0 a 10.')
                continue
            alteracoes[nd] = {'vida_util': vu, 'valor_residual': vr, 'ec': ec,
                              'ativo': 1 if request.form.get(f'ativo_{nd}') else 0}
        m2_txt = request.form.get('m2_tombamento_de', '').strip()
        try:
            novo_m2 = date.fromisoformat(m2_txt) if m2_txt else None
        except ValueError:
            erros.append('Data inicial do acervo (M2) inválida.')
            novo_m2 = vida_util.m2_tombamento_de_configurada()
        data_txt = request.form.get('data_base', '').strip()
        try:
            nova_base = date.fromisoformat(data_txt) if data_txt else None
        except ValueError:
            erros.append('Data-base inválida.')
            nova_base = vida_util.data_base_configurada()
        portaria = ' '.join(request.form.get('portaria_titulo', '').split())
        processo = ' '.join(request.form.get('processo_comissao', '').split())
        if len(portaria) > 300:
            erros.append('Título da portaria muito longo (máximo de 300 caracteres).')
        if len(processo) > 100:
            erros.append('Número do processo muito longo (máximo de 100 caracteres).')
        if erros:
            for e in erros[:10]:
                flash(e, 'danger')
            return redirect(url_for('admin_configuracoes'))

        mudancas = vida_util.salvar_nds(alteracoes)
        for chave, rotulo, novo, antigo in (
                ('portaria_titulo', 'Portaria', portaria, vida_util.portaria_titulo()),
                ('processo_comissao', 'Processo', processo, vida_util.processo_comissao())):
            if novo != antigo:
                vida_util.set_config(chave, novo)
                mudancas.append(f'{rotulo}: "{antigo or "—"}" → "{novo or "—"}"')
        base_antiga = vida_util.data_base_configurada()
        if nova_base != base_antiga:
            vida_util.set_config('data_base', nova_base.isoformat() if nova_base else '')
            mudancas.append('Data-base: '
                            f'{base_antiga.strftime("%d/%m/%Y") if base_antiga else "hoje"} → '
                            f'{nova_base.strftime("%d/%m/%Y") if nova_base else "hoje"}')
        m2_antigo = vida_util.m2_tombamento_de_configurada()
        if novo_m2 != m2_antigo:
            vida_util.set_config('m2_tombamento_de', novo_m2.isoformat() if novo_m2 else '')
            mudancas.append('Acervo M2 a partir de: '
                            f'{m2_antigo.strftime("%d/%m/%Y") if m2_antigo else "últimos 12 meses"} → '
                            f'{novo_m2.strftime("%d/%m/%Y") if novo_m2 else "últimos 12 meses"}')
        if mudancas:
            db.log_admin_action('configuracoes', session['user_id'], '; '.join(mudancas))
            flash(f'Configurações salvas ({len(mudancas)} alteração(ões)).', 'success')
        else:
            flash('Nenhuma alteração.', 'info')
        return redirect(url_for('admin_configuracoes'))

    return render_template('admin/configuracoes.html', nds=nds,
                           bens_por_nd=db.get_asset_count_by_nd(),
                           ec_padrao=vida_util.EC_PADRAO,
                           portaria_titulo=vida_util.portaria_titulo(),
                           processo_comissao=vida_util.processo_comissao(),
                           data_base=vida_util.data_base_configurada(), hoje=date.today(),
                           m2_de=vida_util.m2_tombamento_de_configurada(),
                           m2_de_padrao=vida_util.um_ano_antes(date.today()))


@app.route('/admin/export', methods=['POST'])
@admin_required
def admin_export():
    files = export_all()
    if files:
        flash(f'{len(files)} arquivo(s) exportado(s) para a pasta "output/".',
              'success')
    else:
        flash('Nenhum bem foi avaliado ainda. Nada a exportar.', 'warning')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/export/pdf', methods=['POST'])
@admin_required
def admin_export_pdf():
    pdf_bytes = generate_pdf_report()
    filename = f"relatorio_bens_avaliados_{datetime.now().strftime('%Y%m%d_%H%M')}.pdf"
    return send_file(io.BytesIO(pdf_bytes), mimetype='application/pdf',
                      as_attachment=True, download_name=filename)


@app.route('/admin/backup', methods=['POST'])
@admin_required
def admin_backup():
    result = run_backup()
    if not result['success']:
        flash(f"Falha ao gerar backup: {result['error']}", 'danger')
    elif not result['remote_ok']:
        flash(f"Backup local criado ({result['size_mb']:.1f} MB), mas falhou ao "
              f"copiar para a pasta de rede. Veja backups/backup_log.txt.", 'warning')
    else:
        flash(f"Backup concluído com sucesso ({result['size_mb']:.1f} MB), salvo "
              f"localmente e na pasta de rede.", 'success')
    return redirect(url_for('admin_dashboard'))


# ── Admin — Importação de planilhas ──────────────────────────────────────────

@app.route('/admin/importar')
@admin_required
def admin_importar():
    return render_template('admin/importar_planilhas.html',
                           planilhas=excel_loader.planilhas_status())


def _flash_planilha_result(fname, r):
    nome = planilha_curta_filter(os.path.splitext(fname)[0])
    if r['status'] == 'ok':
        extra = (f" ({r['ignorados']} bem(ns) principal(is) já cadastrado(s) ignorado(s))"
                 if r['ignorados'] else '')
        flash(f"{nome}: {r['inseridos']} bem(ns) importado(s){extra}.", 'success')
    elif r['status'] == 'ja_importada':
        flash(f'{nome}: planilha já importada.', 'info')
    elif r['status'] == 'sem_dados':
        flash(f'{nome}: planilha sem bens.', 'warning')
    else:
        flash(f"{nome}: erro ao ler a planilha ({r.get('erro')}).", 'danger')


@app.route('/admin/importar/planilha', methods=['POST'])
@admin_required
def admin_importar_planilha():
    fname = request.form.get('arquivo', '')
    if fname not in excel_loader.list_planilha_files():
        flash('Planilha não encontrada.', 'danger')
        return redirect(url_for('admin_importar'))
    r = excel_loader.load_excel_file(fname)
    if r['status'] == 'ok' and r['inseridos']:
        db.log_admin_action('importar_planilha', session['user_id'],
                            f"{fname}: {r['inseridos']} bem(ns), {r['ignorados']} ignorado(s)")
    _flash_planilha_result(fname, r)
    return redirect(url_for('admin_importar'))


@app.route('/admin/importar/planilhas', methods=['POST'])
@admin_required
def admin_importar_planilhas():
    total, results = excel_loader.load_excel_files()
    importadas = {f: r for f, r in results.items() if r['status'] == 'ok'}
    for f, r in results.items():
        if r['status'] != 'ja_importada':
            _flash_planilha_result(f, r)
    if importadas:
        db.log_admin_action('importar_planilha', session['user_id'],
                            f"{len(importadas)} planilha(s): {total} bem(ns)")
    elif not any(r['status'] in ('erro', 'sem_dados') for r in results.values()):
        flash('Todas as planilhas já estavam importadas.', 'info')
    return redirect(url_for('admin_importar'))


# ── Admin — Importação do SIGMAS ─────────────────────────────────────────────

@app.route('/admin/sigmas')
@admin_required
def admin_sigmas():
    return render_template('admin/sigmas.html', naturezas=sigmas.listar_naturezas(),
                           situacao=sigmas.SITUACAO, sigmas_url=sigmas.extracao.SIGMAS_WEB_URL,
                           tombamento_ate=sigmas.parse_data(request.args.get('tombamento_ate')))


@app.route('/admin/sigmas/extrair', methods=['POST'])
@admin_required
def admin_sigmas_extrair():
    nd = request.form.get('nd', '').strip()
    if not nd.isdigit():
        flash('Natureza de Despesa inválida.', 'danger')
        return redirect(url_for('admin_sigmas'))
    tombamento_ate = sigmas.parse_data(request.form.get('tombamento_ate'))
    try:
        meta = sigmas.extrair(nd, tombamento_ate)
    except sigmas.SigmasError as e:
        flash(f'ND {nd}: {e}', 'danger')
        return redirect(url_for('admin_sigmas',
                                tombamento_ate=tombamento_ate.isoformat() if tombamento_ate else None))
    flash(f"ND {nd}: {meta['total']} registro(s) extraído(s) do SIGMAS "
          f"({meta['agregacoes']} agregação(ões)) para a planilha “{meta['arquivo']}”.", 'success')
    return redirect(url_for('admin_sigmas_previa', nd=nd))


@app.route('/admin/sigmas/planilha/<nd>')
@admin_required
def admin_sigmas_planilha(nd):
    meta = sigmas.extracao.ultima_extracao(nd) if nd.isdigit() else None
    if not meta:
        abort(404)
    return send_file(sigmas.extracao.caminho_planilha(meta), as_attachment=True,
                     download_name=meta['arquivo'])


@app.route('/admin/sigmas/previa')
@admin_required
def admin_sigmas_previa():
    nd = request.args.get('nd', '').strip()
    if not nd.isdigit():
        flash('Natureza de Despesa inválida.', 'danger')
        return redirect(url_for('admin_sigmas'))
    aplicar = request.args.get('aplicar_avaliacoes', '1') == '1'
    try:
        previa = sigmas.montar_previa(nd, aplicar)
    except sigmas.SigmasError as e:
        flash(str(e), 'danger')
        return redirect(url_for('admin_sigmas'))
    return render_template('admin/sigmas_previa.html', previa=previa, aplicar=aplicar,
                           status_labels=sigmas.STATUS_LABELS, situacao=sigmas.SITUACAO,
                           users={u['id']: u['name'] for u in db.get_all_users()})


@app.route('/admin/sigmas/importar', methods=['POST'])
@admin_required
def admin_sigmas_importar():
    nd = request.form.get('nd', '').strip()
    if not nd.isdigit():
        flash('Natureza de Despesa inválida.', 'danger')
        return redirect(url_for('admin_sigmas'))
    aplicar = request.form.get('aplicar_avaliacoes') == '1'
    try:
        r = sigmas.importar(nd, request.form.get('descricao'), aplicar, session['user_id'])
    except sigmas.SigmasError as e:
        flash(str(e), 'danger')
        return redirect(url_for('admin_sigmas'))
    if r['removidos']:
        flash(f"ND {nd}: {r['removidos']} bem(ns) que não estão mais na extração do SIGMAS "
              f"excluído(s)" + (f", dos quais {r['removidos_avaliados']} avaliado(s)"
                                if r['removidos_avaliados'] else '') + '.', 'warning')
    if not r['inseridos']:
        if not r['removidos']:
            flash(f'ND {nd}: nenhum bem novo para importar.', 'info')
    else:
        detalhes = []
        if r['agregacoes']:
            detalhes.append(f"{r['agregacoes']} agregação(ões)")
        if r['copiar_avaliacao']:
            detalhes.append(f"{r['copiar_avaliacao']} já avaliado(s) pelo grupo")
        if r['atribuir']:
            detalhes.append(f"{r['atribuir']} atribuído(s) ao servidor do grupo")
        if r['livre']:
            detalhes.append(f"{r['livre']} sem distribuição")
        flash(f"ND {nd}: {r['inseridos']} bem(ns) importado(s) em “{r['planilha']}” ("
              + '; '.join(detalhes) + ').', 'success')
    return redirect(url_for('admin_sigmas'))


@app.route('/admin/sigmas/excluir', methods=['GET', 'POST'])
@admin_required
def admin_sigmas_excluir():
    """Exclui a importação do SIGMAS de uma ND: GET mostra a confirmação, POST apaga."""
    nd = (request.values.get('nd') or '').strip()
    if not nd.isdigit():
        flash('Natureza de Despesa inválida.', 'danger')
        return redirect(url_for('admin_sigmas'))
    resumo = sigmas.resumo_exclusao(nd)
    if request.method == 'GET':
        if not resumo['total']:
            flash(f'ND {nd}: não há bens importados do SIGMAS para excluir.', 'info')
            return redirect(url_for('admin_sigmas'))
        return render_template('admin/sigmas_excluir.html', r=resumo)

    justificativa = ' '.join((request.form.get('justificativa') or '').split())
    if resumo['avaliados'] and len(justificativa) < 5:
        flash('Informe a justificativa: há bens avaliados nesta importação.', 'danger')
        return redirect(url_for('admin_sigmas_excluir', nd=nd))
    if request.form.get('confirmar') != nd:
        flash(f'Para confirmar, digite o número da ND ({nd}).', 'danger')
        return redirect(url_for('admin_sigmas_excluir', nd=nd))
    r = sigmas.excluir_importacao(nd, session['user_id'], justificativa or None,
                                  apagar_extracao=request.form.get('apagar_extracao') == '1')
    msg = f"ND {nd}: importação do SIGMAS excluída — {r['removidos']} bem(ns)"
    if r['removidos_avaliados']:
        msg += f", dos quais {r['removidos_avaliados']} avaliado(s)"
    msg += '.'
    if r['extracao_apagada']:
        msg += ' A planilha extraída também foi apagada.'
    flash(msg, 'warning')
    return redirect(url_for('admin_sigmas'))


# ── Admin — Servidores ───────────────────────────────────────────────────────

@app.route('/admin/usuarios', methods=['GET', 'POST'])
@admin_required
def admin_usuarios():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        password = request.form.get('password', '')
        if not name or not password:
            flash('Nome e senha são obrigatórios.', 'warning')
        elif len(password) < 4:
            flash('A senha deve ter pelo menos 4 caracteres.', 'warning')
        else:
            if db.create_user(name, generate_password_hash(password), 'servidor'):
                flash(f'Servidor "{name}" criado com sucesso.', 'success')
            else:
                flash(f'Já existe um usuário com o nome "{name}".', 'danger')
        return redirect(url_for('admin_usuarios'))
    users = db.get_all_users()
    users_progress = {u['id']: u for u in db.get_all_users_progress()}
    return render_template('admin/usuarios.html',
                           users=users,
                           users_progress=users_progress)


@app.route('/admin/usuarios/<int:user_id>/editar', methods=['GET', 'POST'])
@admin_required
def admin_editar_usuario(user_id):
    user = db.get_user_by_id(user_id)
    if not user or user['role'] != 'servidor':
        flash('Servidor não encontrado.', 'danger')
        return redirect(url_for('admin_usuarios'))
    if request.method == 'POST':
        password = request.form.get('password', '')
        if len(password) < 4:
            flash('A senha deve ter pelo menos 4 caracteres.', 'warning')
        else:
            db.update_user_password(user_id, generate_password_hash(password))
            flash(f'Senha de "{user["name"]}" atualizada.', 'success')
            return redirect(url_for('admin_usuarios'))
    return render_template('admin/editar_usuario.html', user=user)


# ── Admin — Distribuição ─────────────────────────────────────────────────────

@app.route('/admin/distribuir', methods=['GET', 'POST'])
@admin_required
def admin_distribuir():
    if request.method == 'POST':
        mode = request.form.get('mode')

        if mode == 'balanceada':
            user_ids = request.form.getlist('user_ids', type=int)
            valid_ids = [u['id'] for u in db.get_all_users() if u['role'] == 'servidor']
            user_ids = [uid for uid in user_ids if uid in valid_ids]
            if len(user_ids) < 2:
                flash('Selecione ao menos 2 servidores para a distribuição balanceada.', 'warning')
            else:
                db.clear_pending_assignments()
                load = db.assign_balanced_spread(user_ids)
                users_by_id = {u['id']: u['name'] for u in db.get_all_users()}
                resumo = ', '.join(
                    f"{users_by_id[uid]}: {load[uid]['groups']} grupos / {load[uid]['assets']} bens"
                    for uid in user_ids
                )
                flash(f'Distribuição balanceada concluída entre {len(user_ids)} servidores. {resumo}.', 'success')
            return redirect(url_for('admin_distribuir'))

        if mode == 'desfazer_distribuicao':
            count = db.clear_pending_assignments()
            flash(f'Distribuição desfeita: {count} bem(ns) pendente(s) voltaram a "não atribuído". '
                  f'Bens já avaliados não foram alterados.', 'success')
            return redirect(url_for('admin_distribuir'))

        user_id = request.form.get('user_id', type=int)
        user = db.get_user_by_id(user_id) if user_id else None
        if not user or user['role'] != 'servidor':
            flash('Selecione um servidor válido.', 'danger')
        elif mode == 'planilha':
            planilha = request.form.get('planilha', '').strip()
            if not planilha:
                flash('Selecione uma planilha.', 'warning')
            else:
                count = db.assign_by_planilha(planilha, user_id)
                flash(f'{count} bens de "{planilha_curta_filter(planilha)}" '
                      f'atribuídos a {user["name"]}.', 'success')
        elif mode == 'grupos_unicos':
            planilha = request.form.get('planilha', '').strip()
            n = request.form.get('n_grupos', type=int, default=0)
            if not planilha:
                flash('Selecione uma planilha.', 'warning')
            elif n <= 0:
                flash('Informe uma quantidade de grupos maior que zero.', 'warning')
            else:
                assets_count, groups_count = db.assign_by_unique_groups(planilha, n, user_id)
                if assets_count == 0:
                    flash(f'Nenhum grupo disponível em "{planilha_curta_filter(planilha)}" para distribuir.', 'warning')
                else:
                    flash(
                        f'{assets_count} bem(ns) em {groups_count} grupo(s) único(s) de '
                        f'"{planilha_curta_filter(planilha)}" atribuídos a {user["name"]}.',
                        'success'
                    )
        elif mode == 'redistribuir':
            from_user_id = request.form.get('from_user_id', type=int)
            from_user = db.get_user_by_id(from_user_id) if from_user_id else None
            if not from_user:
                flash('Selecione o servidor de origem.', 'warning')
            elif from_user_id == user_id:
                flash('Origem e destino não podem ser o mesmo servidor.', 'warning')
            else:
                count = db.reassign_pending(from_user_id, user_id)
                flash(f'{count} bens pendentes de "{from_user["name"]}" '
                      f'redistribuídos para "{user["name"]}".', 'success')
        return redirect(url_for('admin_distribuir'))

    users = db.get_all_users()
    planilhas = db.get_distinct_planilhas()
    unassigned = db.get_unassigned_count_by_planilha()
    users_progress = db.get_all_users_progress()
    unique_unassigned = db.get_unique_unassigned_by_planilha()
    return render_template('admin/distribuir.html',
                           users=users,
                           planilhas=planilhas,
                           unassigned=unassigned,
                           users_progress=users_progress,
                           unique_unassigned=unique_unassigned,
                           offline_summary=db.get_offline_checkout_summary())


# ── Servidor — Avaliação ─────────────────────────────────────────────────────

@app.route('/avaliar')
@login_required
def avaliar():
    if session.get('role') == 'admin':
        return redirect(url_for('admin_dashboard'))
    asset = db.get_next_pending_asset(session['user_id'])
    if asset:
        return redirect(url_for('avaliar_bem', asset_id=asset['id']))
    # Todos concluídos: o servidor pode reabrir qualquer bem para ajustar
    progress = db.get_user_progress(session['user_id'])
    meus_bens = db.get_assets_for_user(session['user_id'])
    return render_template('servidor/avaliar.html',
                           primeiro_bem_id=meus_bens[0]['id'] if meus_bens else None,
                           asset=None,
                           review=None,
                           progress=progress,
                           assets_list=[],
                           prev_id=None,
                           next_in_order_id=None,
                           next_pending_id=None,
                           position=None)


@app.route('/avaliar/<int:asset_id>', methods=['GET', 'POST'])
@login_required
def avaliar_bem(asset_id):
    if session.get('role') == 'admin':
        return redirect(url_for('admin_dashboard'))

    asset = db.get_asset(asset_id)
    if not asset:
        flash('Bem não encontrado.', 'danger')
        return redirect(url_for('avaliar'))

    # Garante que o bem pertence ao servidor logado
    user_asset_ids = {a['id'] for a in db.get_assets_for_user(session['user_id'])}
    if asset_id not in user_asset_ids:
        flash('Este bem não está atribuído a você.', 'danger')
        return redirect(url_for('avaliar'))

    if request.method == 'POST':
        metodologia = request.form.get('metodologia', 'M1')
        if metodologia not in ('M1', 'M2', 'M3'):
            metodologia = 'M1'
        ipca_percentual = None

        if metodologia in ('M1', 'M2'):
            # Preços obrigatórios para M1/M2
            try:
                prices = [float(p) for p in json.loads(request.form.get('prices_json', '[]'))
                          if str(p).strip()]
            except Exception:
                prices = []

            if not prices:
                flash('Adicione ao menos um preço encontrado.', 'danger')
                return _render_avaliar(asset_id, asset)

            # Valor de mercado: usa o campo editável; fallback para a média dos preços
            manual_str = request.form.get('valor_mercado_manual', '').strip()
            if manual_str:
                try:
                    valor = float(manual_str.replace('.', '').replace(',', '.'))
                    if valor <= 0:
                        raise ValueError
                except ValueError:
                    flash('Valor de mercado inválido.', 'danger')
                    return _render_avaliar(asset_id, asset)
            else:
                valor = sum(prices) / len(prices)

        else:  # M3 — Correção IPCA
            prices = []
            ipca_str = request.form.get('ipca_percentual', '').strip()
            if not ipca_str:
                flash('Informe o percentual de correção IPCA.', 'danger')
                return _render_avaliar(asset_id, asset)
            try:
                ipca_percentual = float(ipca_str.replace('.', '').replace(',', '.'))
                if ipca_percentual < 0:
                    raise ValueError
            except ValueError:
                flash('Percentual IPCA inválido.', 'danger')
                return _render_avaliar(asset_id, asset)

            vc = asset.get('valor_contabil')
            if not vc:
                flash('Este bem não possui valor contábil. Não é possível aplicar correção IPCA.', 'danger')
                return _render_avaliar(asset_id, asset)

            valor = vc * (1 + ipca_percentual / 100)

        # Referência do valor pesquisado: obrigatória em M1 (antes de gravar prints);
        # na M2 (acervo) é sempre bem novo equivalente
        referencia_preco = request.form.get('referencia_preco', '').strip() or None
        if metodologia == 'M3':
            referencia_preco = None
        elif metodologia == 'M2':
            referencia_preco = 'novo_equivalente'
        elif referencia_preco not in REFERENCIA_PRECO_LABELS:
            flash('Informe a referência do valor pesquisado.', 'danger')
            return _render_avaliar(asset_id, asset)

        # Screenshots existentes a manter
        try:
            keep_paths = json.loads(request.form.get('existing_screenshots', '[]'))
            if not isinstance(keep_paths, list):
                keep_paths = []
        except Exception:
            keep_paths = []

        # Novos screenshots enviados como screenshot_data_0, screenshot_data_1, ...
        new_paths = []
        idx = 0
        while metodologia != 'M2':   # M2 não usa prints
            data = request.form.get(f'screenshot_data_{idx}', '').strip()
            if not data:
                break
            try:
                try:
                    faixa = int(request.form.get(f'screenshot_faixa_{idx}', '0') or 0)
                except ValueError:
                    faixa = 0
                new_paths.append(_save_screenshot(asset_id, data, idx, faixa))
            except Exception as e:
                flash(f'Erro ao salvar imagem {idx + 1}: {e}', 'warning')
            idx += 1

        all_paths = keep_paths + new_paths
        acervo_ref = None
        if metodologia == 'M2':
            # M2 não usa prints; guarda os bens do acervo (SIGMAS) usados nos preços
            all_paths = []
            acervo_ref = _parse_acervo_ref(request.form.get('acervo_json', ''))
        observacao = request.form.get('observacao', '').strip() or None
        # Ajuste de avaliação já feita (bem reaberto pelo servidor)
        ajuste = db.get_review(asset_id) is not None
        atualizar_grupo = ajuste and request.form.get('aplicar_grupo') == '1'
        atualizados = db.save_review(asset_id, session['user_id'], valor,
                                     screenshot_path=all_paths[0] if all_paths else None,
                                     prices=prices,
                                     screenshot_paths=all_paths if all_paths else None,
                                     observacao=observacao,
                                     metodologia=metodologia,
                                     ipca_percentual=ipca_percentual,
                                     referencia_preco=referencia_preco,
                                     atualizar_grupo=atualizar_grupo,
                                     acervo_ref=acervo_ref)
        if ajuste:
            # Ajuste: permanece no bem, para o servidor conferir o que salvou
            msg = 'Ajustes salvos.'
            if atualizados:
                msg += f' Aplicados também a {atualizados} bem(ns) idêntico(s).'
            flash(msg, 'success')
            return redirect(url_for('avaliar_bem', asset_id=asset_id))
        flash('Avaliação salva!', 'success')

        next_asset = db.get_next_pending_asset(session['user_id'])
        if next_asset:
            return redirect(url_for('avaliar_bem', asset_id=next_asset['id']))
        return redirect(url_for('avaliar'))

    return _render_avaliar(asset_id, asset)


ACERVO_CAMPOS_TEXTO = ('material', 'marca', 'modelo', 'tombamento_de', 'tombamento_ate')


def _parse_acervo_ref(texto):
    """JSON enviado pela tela (M2) → lista saneada dos grupos de bens do acervo usados:
    {nrp, quantidade, nrps, material, marca, modelo, natureza_despesa, tombamento_de,
    tombamento_ate, valor}. Entrada inválida vira lista vazia."""
    try:
        itens = json.loads(texto or '[]')
    except ValueError:
        return []
    if not isinstance(itens, list):
        return []

    def inteiro(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    saida = []
    for it in itens[:50]:
        if not isinstance(it, dict):
            continue
        nrps = [n for n in (inteiro(x) for x in (it.get('nrps') or [])[:1000]) if n is not None]
        try:
            valor = float(it.get('valor'))
        except (TypeError, ValueError):
            continue
        d = {'nrp': inteiro(it.get('nrp')) or (nrps[0] if nrps else None),
             'quantidade': inteiro(it.get('quantidade')) or max(len(nrps), 1),
             'nrps': nrps, 'valor': valor,
             'natureza_despesa': inteiro(it.get('natureza_despesa'))}
        for campo in ACERVO_CAMPOS_TEXTO:
            v = it.get(campo)
            d[campo] = str(v)[:300] if v not in (None, '') else None
        if d['nrp'] is not None:
            saida.append(d)
    return saida


def _render_avaliar(asset_id, asset):
    review = db.get_review(asset_id)
    progress = db.get_user_progress(session['user_id'])
    prev_id, next_id, position, _ = db.get_adjacent_asset_ids(
        session['user_id'], asset_id
    )
    next_pending = db.get_next_pending_asset(session['user_id'])
    next_pending_id = next_pending['id'] if next_pending else None

    # Sidebar: apenas IDs + status leve para não sobrecarregar
    assets_list = db.get_assets_for_user(session['user_id'])

    group_size = db.get_group_size(asset_id)
    group_reviewed_count = db.get_group_reviewed_count(asset_id, session['user_id'])

    return render_template('servidor/avaliar.html',
                           asset=asset,
                           review=review,
                           progress=progress,
                           assets_list=assets_list,
                           prev_id=prev_id,
                           next_in_order_id=next_id,
                           next_pending_id=next_pending_id,
                           position=position,
                           group_size=group_size,
                           group_reviewed_count=group_reviewed_count,
                           in_offline=db.is_offline_checkout(asset_id, session['user_id']))


# ── Servidor — Desfazer avaliação ────────────────────────────────────────────

@app.route('/avaliar/<int:asset_id>/desfazer', methods=['POST'])
@login_required
def desfazer_avaliacao(asset_id):
    if session.get('role') == 'admin':
        return redirect(url_for('admin_dashboard'))
    user_asset_ids = {a['id'] for a in db.get_assets_for_user(session['user_id'])}
    if asset_id not in user_asset_ids:
        flash('Este bem não está atribuído a você.', 'danger')
        return redirect(url_for('avaliar'))
    cascade = request.form.get('cascade') == '1'
    if cascade:
        db.delete_review(asset_id, session['user_id'])
        flash('Avaliações do grupo removidas. Você pode refazê-las agora.', 'info')
    else:
        db.delete_review_single(asset_id)
        flash('Avaliação removida. Você pode refazê-la agora.', 'info')
    return redirect(url_for('avaliar_bem', asset_id=asset_id))


# ── Servidor — Avaliação offline ─────────────────────────────────────────────

def _servidor_only():
    if session.get('role') == 'admin':
        return redirect(url_for('admin_dashboard'))
    return None


@app.route('/offline')
@login_required
def offline_home():
    if (r := _servidor_only()):
        return r
    progress = db.get_user_progress(session['user_id'])
    checkout = db.get_offline_checkout_summary().get(session['user_id'])
    return render_template('servidor/offline.html', progress=progress, checkout=checkout)


@app.route('/offline/pacote', methods=['POST'])
@login_required
def offline_pacote():
    if (r := _servidor_only()):
        return r
    data, filename, n = offline.build_package(session['user_id'], session['user_name'])
    if not n:
        flash('Você não tem bens pendentes para avaliar offline.', 'warning')
        return redirect(url_for('offline_home'))
    return send_file(io.BytesIO(data), mimetype='application/zip',
                     as_attachment=True, download_name=filename)


@app.route('/offline/importar', methods=['POST'])
@login_required
def offline_importar():
    if (r := _servidor_only()):
        return r
    file = request.files.get('arquivo')
    if not file or not file.filename:
        flash('Selecione o arquivo .zip (ou .xlsx) para importar.', 'warning')
        return redirect(url_for('offline_home'))
    try:
        token = offline.save_upload(file)
        offline.parse_upload(token, session['user_id'])
    except offline.OfflineImportError as e:
        flash(str(e), 'danger')
        return redirect(url_for('offline_home'))
    return redirect(url_for('offline_previa', token=token))


@app.route('/offline/importar/<token>')
@login_required
def offline_previa(token):
    if (r := _servidor_only()):
        return r
    preview = offline.load_preview(token, session['user_id'])
    if not preview:
        flash('Prévia não encontrada ou expirada. Envie o arquivo novamente.', 'warning')
        return redirect(url_for('offline_home'))
    counts = {}
    for item in preview['rows']:
        counts[item['status']] = counts.get(item['status'], 0) + 1
    return render_template('servidor/offline_previa.html', token=token,
                           preview=preview, counts=counts)


@app.route('/offline/importar/<token>/confirmar', methods=['POST'])
@login_required
def offline_confirmar(token):
    if (r := _servidor_only()):
        return r
    try:
        res = offline.apply_import(token, session['user_id'])
    except offline.OfflineImportError as e:
        flash(str(e), 'danger')
        return redirect(url_for('offline_home'))
    msg = (f"Importação concluída: {res['gravados']} grupo(s) avaliado(s), "
           f"{res['bens']} bem(ns), {res['prints']} print(s).")
    if res['ignorados']:
        msg += (f" {res['ignorados']} grupo(s) ignorado(s) porque foram avaliados no sistema "
                f"depois da prévia.")
    flash(msg, 'success')
    return redirect(url_for('offline_home'))


@app.route('/offline/importar/<token>/cancelar', methods=['POST'])
@login_required
def offline_cancelar(token):
    if (r := _servidor_only()):
        return r
    if offline.load_preview(token, session['user_id']):
        offline.discard_upload(token)
    flash('Importação cancelada. Nada foi gravado.', 'info')
    return redirect(url_for('offline_home'))


# ── Servidor — Alterar senha ─────────────────────────────────────────────────

@app.route('/minha_senha', methods=['GET', 'POST'])
@login_required
def minha_senha():
    if request.method == 'POST':
        nova = request.form.get('password', '')
        confirma = request.form.get('confirm', '')
        if len(nova) < 4:
            flash('A senha deve ter pelo menos 4 caracteres.', 'warning')
        elif nova != confirma:
            flash('As senhas não coincidem.', 'warning')
        else:
            db.update_user_password(session['user_id'], generate_password_hash(nova))
            flash('Senha alterada com sucesso!', 'success')
            return redirect(url_for('index'))
    return render_template('servidor/minha_senha.html')


# ── Admin — Bens de um servidor ──────────────────────────────────────────────

@app.route('/admin/avaliacoes/<int:asset_id>/desfazer', methods=['POST'])
@admin_required
def admin_desfazer_avaliacao(asset_id):
    asset = db.get_asset(asset_id)
    if not asset:
        flash('Bem não encontrado.', 'danger')
        return redirect(url_for('admin_dashboard'))
    review = db.get_review(asset_id)
    if not review:
        flash('Este bem não possui avaliação registrada.', 'warning')
        return redirect(request.referrer or url_for('admin_dashboard'))
    justificativa = request.form.get('justificativa', '').strip()
    if not justificativa:
        flash('A justificativa é obrigatória para desfazer uma avaliação.', 'warning')
        return redirect(request.referrer or url_for('admin_dashboard'))
    target_user_id = review.get('user_id')
    cascade = request.form.get('cascade') == '1'
    if cascade:
        db.admin_delete_review_group(asset_id, session['user_id'], target_user_id, justificativa)
        flash(f'Avaliações do grupo do bem NRP {asset["nrp"]} desfeitas. O servidor deverá reavaliá-los.', 'success')
    else:
        db.admin_delete_review(asset_id, session['user_id'], target_user_id, justificativa)
        flash(f'Avaliação do bem NRP {asset["nrp"]} desfeita. O servidor deverá reavaliá-lo.', 'success')
    return redirect(request.referrer or url_for('admin_dashboard'))


@app.route('/admin/usuarios/<int:user_id>/bens')
@admin_required
def admin_usuario_bens(user_id):
    user = db.get_user_by_id(user_id)
    if not user or user['role'] != 'servidor':
        flash('Servidor não encontrado.', 'danger')
        return redirect(url_for('admin_usuarios'))
    assets = db.get_assets_for_user(user_id)
    group_reviewed_counts = {
        a['id']: db.get_group_reviewed_count(a['id'], user_id)
        for a in assets if a.get('reviewed_at')
    }
    return render_template('admin/usuario_bens.html', user=user, assets=assets,
                           group_reviewed_counts=group_reviewed_counts,
                           offline=db.get_offline_checkout_summary().get(user_id))


@app.route('/admin/usuarios/<int:user_id>/offline/pacote', methods=['POST'])
@admin_required
def admin_offline_pacote(user_id):
    user = db.get_user_by_id(user_id)
    if not user or user['role'] != 'servidor':
        flash('Servidor não encontrado.', 'danger')
        return redirect(url_for('admin_usuarios'))
    data, filename, n = offline.build_package(user_id, user['name'])
    if not n:
        flash(f'{user["name"]} não tem bens pendentes para avaliação offline.', 'warning')
        return redirect(url_for('admin_usuario_bens', user_id=user_id))
    return send_file(io.BytesIO(data), mimetype='application/zip',
                     as_attachment=True, download_name=filename)


@app.route('/admin/usuarios/<int:user_id>/offline/liberar', methods=['POST'])
@admin_required
def admin_offline_liberar(user_id):
    user = db.get_user_by_id(user_id)
    if not user:
        flash('Servidor não encontrado.', 'danger')
        return redirect(url_for('admin_usuarios'))
    count = db.clear_offline_checkout(user_id)
    flash(f'Marcação offline de {user["name"]} liberada ({count} bem(ns)). Esses bens voltam '
          f'a ser tratados normalmente pela distribuição.', 'success')
    return redirect(url_for('admin_usuario_bens', user_id=user_id))


@app.route('/admin/usuarios/<int:user_id>/export/pdf', methods=['POST'])
@admin_required
def admin_usuario_export_pdf(user_id):
    user = db.get_user_by_id(user_id)
    if not user or user['role'] != 'servidor':
        flash('Servidor não encontrado.', 'danger')
        return redirect(url_for('admin_usuarios'))
    pdf_bytes = generate_pdf_report(user_id=user_id, user_name=user['name'])
    safe_name = re.sub(r'[^\w\-]+', '_', user['name'])
    filename = f"relatorio_{safe_name}_{datetime.now().strftime('%Y%m%d_%H%M')}.pdf"
    return send_file(io.BytesIO(pdf_bytes), mimetype='application/pdf',
                      as_attachment=True, download_name=filename)


# ── Admin — Excluir servidor ─────────────────────────────────────────────────

@app.route('/admin/usuarios/<int:user_id>/excluir', methods=['POST'])
@admin_required
def admin_excluir_usuario(user_id):
    if user_id == session['user_id']:
        flash('Você não pode excluir sua própria conta.', 'danger')
        return redirect(url_for('admin_usuarios'))
    user = db.get_user_by_id(user_id)
    if not user or user['role'] != 'servidor':
        flash('Servidor não encontrado.', 'danger')
        return redirect(url_for('admin_usuarios'))
    db.delete_user(user_id)
    flash(f'Servidor "{user["name"]}" excluído. Os bens avaliados por ele voltaram a pendentes e foram liberados para redistribuição.', 'success')
    return redirect(url_for('admin_usuarios'))


# ── API ──────────────────────────────────────────────────────────────────────

@app.route('/api/progress')
@login_required
def api_progress():
    return jsonify(db.get_user_progress(session['user_id']))


@app.route('/api/ipca')
@login_required
def api_ipca():
    data_inicio = request.args.get('data_inicio', '').strip()
    if not data_inicio:
        return jsonify({'error': 'data_inicio é obrigatório'}), 400
    try:
        hoje = date.today().strftime('%d/%m/%Y')
        url = (f'https://api.bcb.gov.br/dados/serie/bcdata.sgs.433/dados'
               f'?formato=json&dataInicial={data_inicio}&dataFinal={hoje}')
        resp = http_requests.get(url, timeout=10, verify=False)
        resp.raise_for_status()
        data = resp.json()
        if not data:
            return jsonify({'acumulado': 0.0})
        acumulado = 1.0
        for entry in data:
            v = float(entry['valor'].replace(',', '.'))
            acumulado *= (1 + v / 100)
        return jsonify({'acumulado': round((acumulado - 1) * 100, 4)})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/acervo/<int:asset_id>')
@login_required
def api_acervo(asset_id):
    """M2 – acervo patrimonial: bens do SIGMAS tombados a partir da data definida em
    Configurações com o mesmo material+marca+modelo (ou só o mesmo material)."""
    asset = db.get_asset(asset_id)
    if not asset:
        return jsonify({'error': 'Bem não encontrado.'}), 404
    de = vida_util.m2_tombamento_de()
    try:
        dados = sigmas.buscar_similares(asset, de)
    except sigmas.SigmasError as e:
        return jsonify({'error': str(e)}), 502
    dados['tombamento_de'] = de.strftime('%d/%m/%Y')
    return jsonify(dados)


@app.route('/api/print-url', methods=['POST'])
@login_required
def api_print_url():
    """Captura a página inteira do link informado, com marca d'água (link + data/hora).
    Devolve a imagem como data URL; ela entra nos prints do formulário e só é gravada
    quando o servidor salva a avaliação, como os prints colados."""
    payload = request.get_json(silent=True) or {}
    try:
        jpeg, url_final, quando, faixa_px = web_print.capturar(payload.get('url', ''))
    except web_print.PrintError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        app.logger.exception('Falha na captura de página')
        return jsonify({'error': f'Falha inesperada na captura: {e}'}), 500
    return jsonify({
        'data_url': 'data:image/jpeg;base64,' + base64.b64encode(jpeg).decode('ascii'),
        'url': url_final,
        'capturado_em': quando.strftime('%d/%m/%Y %H:%M:%S'),
        'tamanho_kb': len(jpeg) // 1024,
        'faixa_px': faixa_px,
    })


@app.route('/screenshots/<path:filename>')
@login_required
def serve_screenshot(filename):
    return send_from_directory(SCREENSHOTS_DIR, filename)


# ── Utilitários ──────────────────────────────────────────────────────────────

def _save_screenshot(asset_id, data_url, idx=0, faixa=0):
    """Grava o print. faixa > 0 (print capturado pelo link): altura em px da faixa
    com data/link no topo, guardada no nome (`..._f<px>.jpg`) para que o recorte
    a preserve também ao reabrir a avaliação."""
    os.makedirs(SCREENSHOTS_DIR, exist_ok=True)
    if ',' in data_url:
        data_url = data_url.split(',', 1)[1]
    image_bytes = base64.b64decode(data_url)
    img = Image.open(io.BytesIO(image_bytes))
    img = img.convert('RGB')
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    sufixo = f'_f{faixa}' if faixa and 0 < faixa < img.height else ''
    filename = f"{asset_id}_{timestamp}_{idx}{sufixo}.jpg"
    img.save(os.path.join(SCREENSHOTS_DIR, filename), 'JPEG', quality=90, optimize=True)
    return filename


# ── Inicialização ────────────────────────────────────────────────────────────

if __name__ == '__main__':
    db.init_db()
    vida_util.init_tables()   # tabela de vida útil por ND (carrega "Tabela ND.xlsx" na 1ª vez)
    if not db.get_user_by_name('admin'):
        db.create_user('admin', generate_password_hash('admin123'), 'admin')
        print("Usuário admin criado com senha padrão: admin123")
        print("IMPORTANTE: altere a senha após o primeiro acesso.")
    # A importação é feita pelo admin em "Importar" (planilhas ou SIGMAS). Para
    # importar as planilhas automaticamente na inicialização: AUTO_IMPORT_PLANILHAS=1
    if os.environ.get('AUTO_IMPORT_PLANILHAS') == '1':
        excel_loader.load_excel_files()
    total = db.count_assets()
    print(f"Bens carregados no banco: {total}")
    print("Servidor iniciando em http://localhost:5000")
    app.run(debug=False, host='0.0.0.0', port=5000)
