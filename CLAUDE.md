# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

Sistema web interno da Câmara dos Deputados para auxiliar na **reavaliação de bens móveis**. Servidores avaliam 54.430 bens usando uma de três metodologias e registram o valor de mercado. Um administrador distribui os bens entre os servidores e acompanha o andamento. Bens com mesmo tipo+material+marca+modelo são avaliados em grupo: avaliar 1 propaga automaticamente para todos os idênticos do mesmo tipo.

**Stack**: Python 3.12 · Flask · SQLite · Bootstrap 5 · vanilla JS

## Como executar

```bash
# Instalar dependências (apenas na primeira vez)
pip install -r requirements.txt

# Iniciar servidor (inicializa BD; bens são importados pelo admin em /admin/importar)
python app.py
# → http://localhost:5000
# → Admin padrão: admin / admin123
```

O banco `reavaliacao.db` e os screenshots são gerados automaticamente na raiz do projeto. As planilhas originais em `planilhas_excel/` nunca são modificadas.

## Arquitetura

### Backend (`app.py`, `database.py`, `excel_loader.py`, `excel_exporter.py`, `pdf_report.py`, `backup.py`, `offline_package.py`, `web_print.py`)
- **`app.py`**: Flask app com rotas de autenticação, admin e servidor. Na inicialização: cria banco e admin padrão; as planilhas **não** são importadas automaticamente (só com `AUTO_IMPORT_PLANILHAS=1`) — o admin importa em `/admin/importar`, que tem as abas "Planilhas Excel" (`admin_importar`, `admin_importar_planilha`, `admin_importar_planilhas`) e "SIGMAS" (`admin_sigmas*`), com abas em `templates/admin/_importar_tabs.html`. Usa `requests as http_requests` com `verify=False` para a API do BCB (proxy SSL corporativo). Importa `date` de `datetime` para o endpoint `/api/ipca`. `MAX_CONTENT_LENGTH` é 1 GB por causa da importação offline; o hook `limit_upload_size()` limita as demais rotas a 20 MB (só endpoints em `LARGE_UPLOAD_ENDPOINTS` passam disso).
- **`database.py`**: Todas as operações SQLite. Funções nomeadas por entidade (`get_user_*`, `assign_*`, `get_*_progress`, etc.). Funções de remoção de avaliação: `delete_review(asset_id, user_id)` — cascata no grupo do servidor; `delete_review_single(asset_id)` — só este bem; `admin_delete_review(...)` — admin, bem único + audit_log; `admin_delete_review_group(...)` — admin, grupo inteiro + audit_log por bem. `get_group_reviewed_count(asset_id, user_id)` retorna quantas avaliações existem no grupo daquele servidor. `delete_user(user_id)` apaga também as reviews feitas pelo servidor removido (bens voltam a pendentes), além de liberar assignments. `get_reviews_for_report(user_id=None)` retorna os bens avaliados (com dados do bem, da avaliação e do avaliador) para o relatório PDF; `user_id=None` traz todos, informado restringe a um servidor.
- **`offline_package.py`**: avaliação offline (servidor sem acesso à rede da Câmara). `build_package(user_id, user_name)` gera um `.zip` com `avaliacao.xlsx` (aba `Avaliação`: **uma linha por grupo** pendente do servidor, código `G0001`…, coluna oculta `ID` = bem representante de menor id; colunas amarelas editáveis — metodologia, Preço 1..5, valor de mercado com fórmula de média, referência, observação — com validação de dados; demais colunas bloqueadas por proteção sem senha; aba `_controle` *veryHidden* com versão/`user_id`/data), `LEIA-ME.txt`, `TUTORIAL.html` (cópia de `static/tutorial_offline.html`) e uma pasta vazia `prints/G0001 - <descrição ASCII>/` por grupo; marca os bens em `offline_checkouts`. Os grupos seguem a chave da propagação de `save_review` (tipo+material+marca+modelo, **sem planilha**), via `db.get_pending_groups_for_user`. Importação em duas etapas: `save_upload()` grava o arquivo em `offline_uploads/<token>/`, `parse_upload()` monta a prévia (status por linha: `ok`, `aviso`, `erro`, `conflito`, `ja_importado`; linhas em branco ignoradas) e salva `preview.json`; `apply_import()` reconfere cada grupo (`db.get_user_group_state`) e grava `ok`/`aviso` com `save_review(..., origem='offline')`. Prints são associados pelo código `G\d{4,}` em qualquer parte do caminho dentro do zip, validados com Pillow e salvos como JPEG ≤1280px (`<asset_id>_<ts>_off<idx>.jpg`). M3 usa `ipca_acumulado_por_data()` — uma única chamada à série 433 com 3 tentativas (a API do BCB dá 502 intermitente). Uploads com mais de 1 dia são apagados em `cleanup_old_uploads()`.
- **`excel_loader.py`**: Lê cada `.xlsx` com `openpyxl`. Detecta dinamicamente a linha de cabeçalho via `_find_data_start()` (busca "NRP" nas primeiras 20 linhas; fallback = 8). Commita por planilha para ser resiliente a interrupções. `load_excel_file(fname)` importa uma planilha (retorna `status` `ok`/`ja_importada`/`sem_dados`/`erro`); `load_excel_files()` todas as pendentes; `planilhas_status()` alimenta a aba de importação; `list_planilha_files()` ignora os temporários `~$`. Uma planilha conta como importada quando há bens com aquele `planilha` **e `fonte IS NULL`** (bens do SIGMAS no mesmo agrupamento não contam, para a planilha ainda poder trazer as agregações). Ignora bens principais cujo NRP já existe no sistema (ex.: vindos do SIGMAS). Importações registradas no `audit_log` (`importar_planilha`).
- **`sigmas_import.py`**: importação de bens principais por ND pela API do projeto `api_sigmas` (FastAPI, `C:\Users\P_8357\Documents\Code\api_sigmas`, endpoints `/reavaliacao/naturezas` e `/reavaliacao/bens`, que leem a view `ViwPatriRegistroPatrimonialBI`). URL em `SIGMAS_API_URL` (padrão `http://127.0.0.1:8000`; `requests` com `trust_env=False` para não passar pelo proxy). Filtro fixo situação `REGULAR` + data de corte (padrão 31/12/2022). Só **acrescenta**: NRPs de bens principais já cadastrados nunca são alterados. `classificar()` decide o destino de cada bem novo pela chave de grupo da propagação (material+marca+modelo, sem planilha): grupo avaliado em M1/M2 → copia a review e atribui ao avaliador (`aplicar_avaliacoes`); grupo avaliado em M3 → só atribui (o valor do M3 depende de valor contábil/data de cada bem); grupo pendente distribuído → atribui ao mesmo servidor; senão fica livre. Grava via `db.insert_sigmas_assets()` (uma transação, reconfere NRPs, `row_index` continua após o maior da planilha, registra `importar_sigmas` no `audit_log`). A planilha de destino é a já usada para a ND (`get_planilha_for_nd`) ou `ND <nd> - <descrição>`; a descrição vem sugerida do nome da planilha Excel da ND (`descricao_sugerida`) e, se mantida, usa-se o nome exato do arquivo (mesmo agrupamento quando a planilha for importada depois). O SIGMAS **não tem agregações** nem "Valor Atual" (fica NULL). Telas: `/admin/sigmas` (lista de NDs) → prévia → importar.
- **`excel_exporter.py`**: Copia os `.xlsx` originais para `output/` e preenche a coluna 10 (VMB). As planilhas têm 18 colunas originais e a coluna 11 é o "ESTADO DE CONSERVAÇÃO (EC)", que **não deve ser sobrescrita**; por isso metodologia (`M1`/`M2`/`M3`) vai na coluna extra 19 e a referência do valor pesquisado (rótulo legível) na coluna 20, ambas com cabeçalho escrito na linha de cabeçalho (detectada via `_find_data_start`) copiando o estilo da coluna 18. Bens com `fonte='sigmas'` não têm linha no original: vão para um arquivo gerado `<planilha>_SIGMAS_avaliado_<data>.xlsx` com as mesmas 20 colunas (`SIGMAS_HEADERS`).
- **`backup.py`**: `run_backup()` gera um `.zip` com snapshot consistente do banco (`sqlite3.backup`, seguro com WAL e app rodando) + `screenshots/`, salva em `backups/` e copia para a pasta de rede do SEREG (`REMOTE_BACKUP_DIR`); remove backups com mais de `RETENTION_DAYS` (30) nos dois destinos e registra tudo em `backups/backup_log.txt`. Executável via `python backup.py` (Agendador de Tarefas do Windows) ou pelo botão "Backup Agora" do dashboard (`POST /admin/backup`). Falha na cópia de rede não invalida o backup local (`remote_ok=False`).
- **`web_print.py`**: captura da página inteira a partir de um link colado na tela de avaliação (`POST /api/print-url`, JSON `{url}` → `{data_url, url, capturado_em, tamanho_kb}`). Usa **Playwright** com o navegador já instalado (`channel` = `PRINT_URL_BROWSER`, padrão `msedge`; não precisa de `playwright install`), viewport 1280px, rola a página para carregar imagens tardias e corta em `MAX_H` (12.000px). `aplicar_marca_dagua()` acrescenta uma faixa no topo com data/hora e o link completo e uma marca d'água diagonal repetida (link + data/hora). Por segurança só captura endereços públicos: `validar_url()` e um `page.route` bloqueiam localhost/rede interna, inclusive em redirecionamentos e sub-recursos (`PRINT_URL_PERMITIR_REDE_INTERNA=1` libera a rede interna, mantendo bloqueado o loopback). No máximo `MAX_CONCURRENT` (2) capturas simultâneas. A imagem volta como data URL e entra nos prints do formulário — só é gravada ao salvar a avaliação.
- **`pdf_report.py`**: Gera o relatório PDF (`reportlab`) dos bens já avaliados via `generate_pdf_report(user_id=None, user_name=None)`. Agrupa em uma única entrada os bens com mesma assinatura de avaliação (planilha+tipo+material+marca+modelo + mesmos `valor_mercado`/`metodologia`/`ipca_percentual`/`observacao`/`referencia_preco`/`screenshot_paths`/`user_id`), listando **todos** os NRPs incluídos (ordem numérica, em parágrafos de `NRP_CHUNK` itens colocados fora do `KeepTogether` para que grupos com milhares de bens possam quebrar entre páginas). Cada entrada mostra metodologia, valor de mercado, referência do valor pesquisado (se houver), avaliador, data, observação (se houver) e as imagens (lidas de `SCREENSHOTS_DIR`).

### Banco de dados (SQLite WAL)
- `users`: admin + servidores com senha hash (werkzeug)
- `assets`: 54.430 bens importados das planilhas (somente leitura lógica). Campos relevantes: `tipo TEXT` (NULL = bem principal, "Agregação" = agregação), `material`, `marca`, `modelo`, `data_tombamento TEXT` (formato `dd/mm/yyyy`), `valor_contabil REAL`, `valor_atual REAL`, `fonte TEXT` (NULL = planilha Excel; `'sigmas'` = importado da API do SIGMAS, com `valor_atual` NULL).
- `assignments`: mapeamento servidor → bem (admin distribui)
- `reviews`: resultado da avaliação, indexado por `asset_id` (UNIQUE). Colunas adicionadas progressivamente via `ALTER TABLE` em `init_db()`:
  - `valor_mercado REAL` — valor final registrado
  - `prices TEXT` — JSON array de floats com os preços pesquisados
  - `screenshot_path TEXT` — compat. legada (primeiro screenshot)
  - `screenshot_paths TEXT` — JSON array de caminhos de screenshots
  - `observacao TEXT`
  - `metodologia TEXT DEFAULT "M1"` — `M1`, `M2` ou `M3`
  - `ipca_percentual REAL` — percentual IPCA acumulado (apenas M3)
  - `referencia_preco TEXT` — referência do valor pesquisado (**obrigatória** em M1/M2, NULL em M3): `usado_identico` (Bem usado idêntico), `usado_similar` (Bem usado com similar potencial de serviço), `novo_equivalente` (Bem novo equivalente). Rótulos em `pdf_report.REFERENCIA_PRECO_LABELS` (exposto ao Jinja como global). As chaves antigas (`usado_igual`, `novo_igual`, `novo_similar`) são convertidas em `init_db()` e aceitas na importação offline (`REFERENCIA_PRECO_LEGADO*`)
  - `origem TEXT` — `'offline'` quando veio de importação de pacote offline; NULL = tela de avaliação
  - `user_id INTEGER` — servidor que avaliou
  - `updated_at TEXT`
- `offline_checkouts`: bens pendentes incluídos no último pacote offline baixado pelo servidor (`asset_id` PK, `user_id`, `created_at`). Baixar novo pacote substitui a marcação do servidor; `save_review` remove as linhas de bens avaliados; o admin pode liberar (`clear_offline_checkout`). Bens marcados são **preservados** por `clear_pending_assignments`, `assign_balanced_spread` e `reassign_pending`.
- `audit_log`: registro de ações administrativas sensíveis (desfazer avaliações; `importar_sigmas`, com `asset_id` NULL e o resumo da importação em `justificativa`). Campos: `action`, `asset_id`, `admin_id`, `target_user_id`, `justificativa`, `created_at`. Ao desfazer um grupo, cada bem removido gera uma entrada separada.

### Agrupamento de bens
A chave de grupo é `COALESCE(tipo,'') || '~~' || material || '~~' || marca || '~~' || modelo`. Bens principais (tipo IS NULL) e agregações (tipo = 'Agregação') são grupos separados mesmo com mesmo material+marca+modelo. Todas as queries de propagação, contagem única e distribuição usam `COALESCE(tipo,'')` para respeitar essa separação. Índice `idx_assets_group (planilha, tipo, material, marca, modelo)` acelera essas queries de agrupamento.

### Distribuição
- `assign_by_unique_groups(planilha, n_grupos, user_id)`: seleciona N grupos únicos ainda não atribuídos de uma planilha e atribui todos os bens de cada grupo ao servidor. Garante que nenhum grupo seja dividido entre servidores.
- `assign_balanced_spread(user_ids)`: redistribui **todos** os bens pendentes (sem review, de qualquer planilha) entre os servidores em `user_ids`. Como avaliar 1 bem de um grupo propaga para os demais do mesmo grupo, a unidade real de esforço é o grupo, não o bem — a função ordena todos os grupos por tamanho decrescente e atribui cada um ao servidor com menos grupos no momento. Isso espalha os grupos gigantes (centenas/milhares de bens idênticos) entre servidores diferentes antes de nivelar o restante. Acionado pelo botão "Distribuição Balanceada" em `/admin/distribuir` (modo `balanceada`).
- `clear_pending_assignments()`: remove as atribuições de bens ainda **não avaliados** (preserva as de bens já avaliados e as de bens em avaliação offline). Usado internamente por `assign_balanced_spread` e exposto sozinho pelo botão "Desfazer Distribuição" em `/admin/distribuir` (modo `desfazer_distribuicao`), que zera toda a distribuição pendente sem tocar em avaliações já feitas.

### Metodologias de avaliação
- **M1 – Pesquisa de mercado**: servidor registra preços + prints; valor = média (editável).
- **M2 – Acervo patrimonial**: idêntico ao M1, botões de busca em e-commerce ocultos.
- **M3 – Correção IPCA**: valor = `valor_contabil × (1 + ipca_percentual/100)`. IPCA buscado via `GET /api/ipca?data_inicio=dd/mm/yyyy` → API BCB série 433. Sem obrigatoriedade de prints.

### Frontend (`templates/`, `static/`)
- `base.html`: layout Bootstrap 5 + navbar contextual (admin vs. servidor). Servidores têm links "Avaliar", "Offline" e "Senha" na navbar.
- `admin/`: dashboard (progresso global + por planilha com únicos), gerência de servidores, distribuição por grupos únicos, `usuario_bens.html` (botão "Pacote offline" que gera o pacote do servidor, aviso de reserva offline com botão "Liberar reserva", tabela de bens com metodologia + selo "offline" quando importado, referência do valor pesquisado + desfazer com justificativa; quando o bem tem similares avaliados, exibe checkbox para desfazer o grupo inteiro).
- `servidor/avaliar.html`: tela principal — sidebar com filtro de texto + toggle "Só pendentes", seletor de metodologia (radio M1/M2/M3), botões de pesquisa (`#section-search-links`: Mercado Livre/Amazon/Google Shopping/Buscapé + Claude/ChatGPT/Gemini com prompt de pesquisa pré-preenchido via query string e copiado para a área de transferência, classe `.btn-ai-search`), seção de preços (`#section-prices`), seção IPCA (`#section-ipca`), seção de prints (`#section-screenshots`, oculta em M3; aceita colar/arrastar imagem ou colar um link em `#print-url-input` e clicar "Capturar página"; cada miniatura tem botão de recorte que abre `#modal-crop` — seleção por arraste com cantos ajustáveis, feita em canvas no navegador; em prints capturados pelo link (`faixa_px` devolvido pela API) a faixa com link/data fica fora da área selecionável e é recolocada acima do recorte), campo de valor de mercado editável, radio "Referência do valor pesquisado" (`#section-referencia`, oculto em M3), observação, botão "Refazer" que abre modal — se `group_reviewed_count > 1` oferece opção de desfazer só este bem ou todos os similares do grupo.
- `servidor/minha_senha.html`: formulário de alteração de senha.
- `servidor/offline.html`: baixar pacote offline e enviar `.zip`/`.xlsx` para importação. `servidor/offline_previa.html`: prévia da importação agrupada por status, com botões "Gravar N grupo(s)" e "Cancelar".
- `static/tutorial_offline.html`: tutorial do servidor para a avaliação offline. Página **autônoma** (CSS inline, sem CDN nem imagens externas, claro/escuro) porque é aberta sem acesso à rede; vai no pacote como `TUTORIAL.html` e é linkada na tela Offline. Ao mudar o fluxo offline, atualize-a junto.
- `servidor/avaliar.html` mostra um aviso quando o bem está no pacote offline do servidor (`in_offline`).
- `static/app.js`: gerência de preços (add/remove/média), `switchMetodologia()` (alterna seções/labels/readonly), `fetchIPCA()` (async fetch para `/api/ipca`, lê `data-tombamento` e `data-vc` do elemento `#section-ipca`), `updateIPCAValor()` (calcula valor de mercado em M3), screenshots (compressão canvas JPEG 1280px, clipboard, drag&drop, file picker), botões `.btn-ai-search` (copiam `data-ai-prompt` para a área de transferência via `navigator.clipboard`), validação no submit (M3 não exige preços nem prints), filtro da sidebar.

### Dados passados ao JS no template
Os valores de `valor_contabil` e `data_tombamento` são passados via atributos `data-vc` e `data-tombamento` no elemento `#section-ipca` (não como variáveis JS globais), para evitar dependência de ordem de execução entre scripts.

### Filtros Jinja2 (`app.py`)
- `brl`: formata float como `R$ 1.234,56`
- `planilha_curta`: extrai a parte após ` - ` do nome da planilha
- `strip_codigo`: remove código numérico entre parênteses do campo material
- `data_br`: converte data ISO (`2026-10-15T13:50:21`) para `15/10/2026 13:50`

### API endpoints relevantes
- `GET /api/ipca?data_inicio=dd/mm/yyyy` — retorna `{"acumulado": 48.52}` (IPCA % acumulado desde a data até hoje). Usa `requests.get(..., verify=False)` por causa do proxy SSL da rede corporativa.
- `GET /screenshots/<path>` — serve screenshots salvos.
- `POST /admin/export/pdf` — gera e baixa o relatório PDF global (todos os servidores).
- `POST /admin/usuarios/<user_id>/export/pdf` — gera e baixa o relatório PDF restrito a um servidor.
- `POST /admin/backup` — executa `backup.run_backup()` e informa o resultado via flash.
- `GET /offline` · `POST /offline/pacote` · `POST /offline/importar` · `GET /offline/importar/<token>` · `POST /offline/importar/<token>/confirmar|cancelar` — avaliação offline do servidor.
- `POST /admin/usuarios/<user_id>/offline/pacote` (gera o pacote de um servidor) · `POST /admin/usuarios/<user_id>/offline/liberar` (libera a reserva offline).
- `GET /admin/sigmas?tombamento_ate=aaaa-mm-dd` · `POST /admin/sigmas/previa` · `POST /admin/sigmas/importar` — importação de bens por ND pela API do SIGMAS.

### Fluxo principal
1. Admin cria servidores (`/admin/usuarios`) e distribui bens (`/admin/distribuir`) por planilha, grupos únicos ou redistribuição.
2. Servidor acessa `/avaliar`, escolhe a metodologia (M1/M2/M3), avalia o bem e salva.
3. Ao salvar: `save_review()` propaga automaticamente para todos os bens com mesmo `tipo+material+marca+modelo` sem review (`INSERT OR IGNORE`), persistindo também `metodologia` e `ipca_percentual`.
   - **Reabrir para ajustes**: quando o servidor conclui tudo, `/avaliar` mostra o botão "Reabrir avaliações para ajustes" (leva ao primeiro bem; a sidebar dá acesso aos demais). Em bem já avaliado o formulário vem preenchido, o botão vira "Salvar ajustes" e, após salvar, o servidor permanece no bem. Se há outros idênticos avaliados do mesmo servidor, o checkbox `aplicar_grupo` (marcado por padrão) chama `save_review(..., atualizar_grupo=True)`, que sobrescreve também as reviews dos idênticos **atribuídos ao mesmo servidor** e retorna quantas foram alteradas.
4. Admin acompanha via dashboard e pode desfazer avaliações com justificativa (`audit_log`). Ao desfazer, se o bem pertence a um grupo com múltiplos similares avaliados, o modal oferece checkbox para reverter o grupo inteiro (cada bem gera entrada no `audit_log`). O servidor também pode desfazer pela tela de avaliação, com escolha entre "só este bem" ou "todos os similares".
5. Admin exporta resultados em `/admin/export` → gera `output/<planilha>_avaliado_<data>.xlsx` com VMB (coluna 10), metodologia (coluna 19) e referência do valor pesquisado (coluna 20) preenchidas; o EC (coluna 11) é preservado.
6. Admin gera relatório PDF dos bens avaliados (botão "Exportar PDF" no dashboard ou na tela de bens de um servidor) → `pdf_report.generate_pdf_report()`.

## Arquivos de dados
- `planilhas_excel/`: 9 planilhas xlsx com os bens (NUNCA modificar)
- `reavaliacao.db`: banco SQLite gerado automaticamente
- `screenshots/`: prints salvos como `<asset_id>_<timestamp>_<idx>.jpg`
- `output/`: Excel exportado com avaliações preenchidas
- `backups/`: zips de backup (banco + screenshots) e `backup_log.txt` (ignorado no git)
- `offline_uploads/`: arquivos enviados na importação offline aguardando confirmação (temporários, ignorado no git)
