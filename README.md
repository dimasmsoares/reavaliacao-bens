# Sistema de Reavaliação de Bens Móveis

Sistema web interno desenvolvido para auxiliar a **Câmara dos Deputados** no processo periódico de reavaliação de bens móveis patrimoniais. O sistema organiza o trabalho de múltiplos servidores que pesquisam o valor de mercado de cada bem e registram os valores encontrados junto com prints comprobatórios.

---

## Visão Geral

O processo de reavaliação exige que cada bem tenha seu **valor de mercado atual** pesquisado e documentado. Com 54.430 bens distribuídos em 9 planilhas Excel, o sistema permite que:

- O **administrador** distribua os bens entre os servidores e acompanhe o andamento em tempo real.
- Cada **servidor** acesse apenas sua parcela de bens, realize as pesquisas, registre os preços e annexe os prints correspondentes.
- Bens **idênticos** (mesmo tipo, material, marca e modelo) sejam avaliados uma única vez — a avaliação é propagada automaticamente para os demais.
- Ao final, os dados sejam exportados de volta para os arquivos Excel originais com a coluna de valor de mercado preenchida.

---

## Pré-requisitos

- Python 3.12 ou superior
- As planilhas Excel na pasta `planilhas_excel/` (já incluídas no repositório)

> **Compatibilidade:** Windows, Linux e macOS são totalmente suportados.

---

## Instalação e Inicialização

### 1. Instalar as dependências

```bash
pip install -r requirements.txt
```

A captura de página pelo link (tela de avaliação, botão "Capturar página") usa o
Playwright com o **Microsoft Edge** já instalado no Windows — não é preciso rodar
`playwright install`. Para usar o Chrome: `PRINT_URL_BROWSER=chrome`. Por segurança,
só endereços públicos são capturados; `PRINT_URL_PERMITIR_REDE_INTERNA=1` libera a rede interna.

### 2. Iniciar o servidor

```bash
python app.py
```

Na primeira execução, o sistema automaticamente:
- Cria o banco de dados (`reavaliacao.db`)
- Cria o usuário administrador padrão

Os bens **não** são importados automaticamente: o administrador escolhe a origem na tela **Importar** (veja abaixo). Para voltar a importar as planilhas na inicialização, defina a variável de ambiente `AUTO_IMPORT_PLANILHAS=1`.

O servidor estará disponível em **http://localhost:5000**

> **Acesso inicial:** usuário `admin`, senha `admin123`  
> Altere a senha padrão antes de colocar o sistema em uso.

---

## Como Utilizar

### Perfil Administrador

#### 1. Cadastrar os Servidores

Acesse **Servidores** no menu superior e crie um login para cada servidor que participará do processo.

#### Importar os Bens

Acesse **Importar** no menu superior. Há duas abas, que podem ser usadas juntas:

**Planilhas Excel** — lista os arquivos de `planilhas_excel/` com a situação de cada um. Importe uma planilha com **Importar** ou todas as pendentes de uma vez. Cada planilha é importada uma única vez; bens principais cujo NRP já está no sistema (por exemplo, vindos do SIGMAS) não são duplicados, então a planilha traz só os que faltam e as **agregações**.

**SIGMAS** — extrai os bens de uma Natureza de Despesa direto do SIGMAS, **com as agregações**, e importa só os que faltam. A extração repete no navegador o caminho *Patrimônio > Relatórios > Relatório genérico* (campos Natureza de Despesa, NRP, Material, Marca, Modelo, Situação do Bem = REGULAR, Data de Tombamento, Valor Contábil e Valor Atualizado, "Em Excel", botão "Bens com Agregações"; veja `gravacao_rel_extracao_bens.json`), usando o Microsoft Edge sem janela e o login do Windows de quem executa o sistema. O relatório baixado é transferido para uma cópia da `PLANILHA MODELO.xlsx`, gravada em `planilhas_sigmas/`.

1. A tela lista as NDs da tabela de Configurações, com os bens principais e as agregações já cadastrados e a última extração de cada uma. Opcionalmente, informe "Tombados até" (em branco, todos os bens da ND).
2. Clique em **Extrair do SIGMAS** na ND desejada (de segundos a alguns minutos). A planilha gerada pode ser baixada pelo ícone do Excel; uma nova extração substitui a anterior.
3. A **Prévia** mostra quantos registros já estão no sistema (não são alterados), quantos são novos (e quantos deles são agregações) e o destino de cada um.
4. Clique em **Importar**. Bens novos de uma ND que já existe entram no mesmo grupo do dashboard; para uma ND nova, informe a descrição (já vem preenchida).

Na planilha gerada, as colunas A–I e R vêm do SIGMAS; o EC é o da ND em Configurações; PUB, Fator PUB, PVU e Fator PVU são calculados como na tela Planilhas; o FR é a fórmula da planilha; VMB e VBR ficam em branco.

A importação também **exclui** os bens da ND que estão no sistema mas não aparecem na extração (baixados ou com outra situação, tombados depois da data "Tombados até", com a ND alterada etc.), inclusive os já avaliados — a avaliação, a distribuição e a reserva offline deles também são excluídas. A prévia mostra quantos e quais serão excluídos, destacando os avaliados, e a exclusão fica no `audit_log` (`excluir_sigmas`, com os NRPs). Uma extração vazia não exclui nada.

Para desfazer uma importação, o botão de **lixeira** da ND abre a tela **Excluir importação do SIGMAS**, que mostra quantos bens serão excluídos (avaliados, distribuídos e em pacote offline) e exclui **todos os bens da ND importados do SIGMAS**, com avaliações, distribuição e reservas offline. Bens da ND vindos de planilha Excel são mantidos. Para confirmar, é preciso digitar o número da ND; havendo bens avaliados, a justificativa é obrigatória. Opcionalmente, apaga também a planilha extraída. A ação fica no `audit_log` (`excluir_importacao_sigmas`).

Um bem principal já existe se o NRP já está cadastrado; uma agregação já existe se há agregação com o mesmo NRP, material, marca e modelo (contando as repetidas). A mesma regra vale na aba Planilhas Excel, então extrair do SIGMAS e importar a planilha da mesma ND não duplica bens.

Bens novos idênticos (mesmo tipo+material+marca+modelo) a um grupo que já existe seguem as regras do sistema:
- grupo já avaliado em M1/M2: recebem a mesma avaliação e vão para o mesmo servidor (pode ser desligado na prévia);
- grupo avaliado em M3: ficam pendentes com o mesmo servidor (o valor depende do valor contábil e da data de cada bem);
- grupo pendente já distribuído: vão para o mesmo servidor;
- demais: ficam sem distribuição.

> Cada importação é registrada no `audit_log`. Variáveis de ambiente: `SIGMAS_WEB_URL` (padrão `https://sigmas-pro.camara.gov.br`) e `SIGMAS_BROWSER` (padrão `msedge`). A API do SIGMAS (`api_sigmas`) continua sendo usada só pela M2.

#### 2. Distribuir os Bens

Acesse **Distribuir** no menu superior. Existem estas formas de atribuir ou desfazer a distribuição:

| Modalidade | Quando usar |
|---|---|
| **Por planilha** | Designa uma categoria inteira a um servidor específico |
| **Por grupos únicos** | Atribui N grupos únicos de uma planilha. Cada grupo (mesmo tipo+material+marca+modelo) conta como 1, mas todos os bens do grupo são distribuídos juntos |
| **Desfazer distribuição** | Remove de uma vez todas as atribuições de bens ainda não avaliados, de todos os servidores e planilhas, voltando-os ao estado "não atribuído" |
| **Distribuição balanceada** | Redistribui de uma vez todos os bens ainda não avaliados (de todas as planilhas) entre os servidores marcados, equilibrando pelo número de grupos. Os grupos maiores são espalhados um por servidor antes de nivelar o restante, evitando que um único servidor concentre vários grupos gigantes |
| **Redistribuir** | Move os bens ainda não avaliados de um servidor para outro (ex: licença) |

> Os bens já avaliados não são afetados por nenhuma dessas ações.

#### 3. Acompanhar o Andamento

O **Dashboard** (`/admin`) exibe:
- Progresso geral com total de bens avaliados
- Progresso individual de cada servidor
- Progresso por planilha, discriminando bens principais, agregações e grupos únicos

#### 4. Ver Bens de um Servidor

Na tela **Planilhas**, o admin escolhe uma planilha e vê a tabela de bens nas mesmas colunas da planilha Excel, com o VMB já registrado. Passando o mouse sobre o VMB aparecem metodologia, referência, avaliador, data e observação; clicando no NRP abrem os prints da avaliação. Há filtro por situação (todos, avaliados, pendentes), busca e paginação. Os nomes das planilhas no Dashboard também abrem essa tela.

Na tela **Configurações**, o admin edita a tabela de parâmetros por Natureza de Despesa (vida útil, EC, valor residual e ativo), carregada inicialmente do arquivo `Tabela ND.xlsx`, a data-base do cálculo (em branco = data de hoje) e os dados da comissão de reavaliação — título da portaria e número do processo —, que aparecem no cabeçalho das planilhas extraídas do SIGMAS e no relatório PDF. Na tela Planilhas: PUB = anos inteiros desde o tombamento até a data-base, limitado à vida útil da ND; PVU = vida útil − PUB; Fator PUB = PUB ÷ vida útil × 10, com arredondamento matemático; Fator PVU = 10 − Fator PUB; FR (Fator de Reavaliação) = (4 × EC + 6 × Fator PVU − 3 × Fator PUB) ÷ 100, com o EC (Estado de Conservação) de cada ND, editável em Configurações (padrão 8). Ex.: computador com vida útil de 5 anos e 2 anos de uso → PUB 2, PVU 3, Fator PUB 4, Fator PVU 6, FR 0,56. VBR (Valor do Bem Reavaliado), sempre arredondado para reais inteiros (sem centavos) = VMB × FR quando o preço pesquisado é de bem novo; quando é de bem usado (ou sem referência, como na M3), VBR = VMB.
Na tela **Servidores**, clique em **Bens** para ver a lista completa de bens atribuídos a um servidor, com valor de mercado, metodologia utilizada, referência do valor pesquisado, observação e data de avaliação.

Para desfazer uma avaliação, clique no botão de desfazer e informe a justificativa. Quando o bem pertence a um grupo com vários bens similares avaliados, o modal exibe um checkbox opcional **"Desfazer também para todos os bens similares do grupo"**, permitindo reverter o grupo inteiro de uma só vez. Todas as remoções são registradas no `audit_log`.

#### 5. Exportar os Resultados

Clique em **Exportar Excel** no Dashboard. O sistema gera cópias das planilhas originais em `output/` com a
coluna 10 (VMB) preenchida com o valor de mercado. Nenhuma coluna é acrescentada: metodologia e referência do
valor pesquisado ficam no sistema (tela **Planilhas** e relatório PDF).

> As demais colunas originais, inclusive a 11 (Estado de Conservação), são preservadas.

Bens importados do SIGMAS não têm linha nas planilhas originais: para eles é gerado um arquivo à parte, `<planilha>_SIGMAS_avaliado_<data>.xlsx`, com as mesmas colunas.

#### 6. Exportar Relatório em PDF

O botão **Exportar PDF** gera um relatório com os bens já avaliados, disponível em dois níveis:
- **Dashboard**: relatório global, com os bens avaliados por todos os servidores.
- **Tela de bens de um servidor**: relatório restrito às avaliações daquele servidor.

Bens idênticos avaliados em grupo (mesmo tipo+material+marca+modelo e mesmos dados de avaliação) aparecem como uma única entrada no relatório, listando os NRPs incluídos. Para cada entrada são exibidos: metodologia utilizada, valor de mercado, referência do valor pesquisado (se informada), observação (se houver) e as imagens (prints) anexadas.

#### 7. Fazer Backup

O botão **Backup Agora** no Dashboard gera imediatamente um `.zip` com o banco de dados e todos os prints, salvo em `backups/` e copiado para a pasta de rede do SEREG. Veja a seção [Backup](#backup) para o agendamento automático.

#### 8. Avaliação Offline (visão do administrador)

Na tela de bens de um servidor, o botão **Pacote offline** gera o pacote de avaliação offline daquele servidor (útil para enviá-lo por outro meio). Enquanto um servidor tem pacote baixado, os bens pendentes do pacote ficam **reservados** para ele: a distribuição balanceada, "desfazer distribuição" e "redistribuir" não os movem. A tela **Distribuir** lista os servidores com reserva, e o botão **Liberar reserva** (na tela de bens do servidor) devolve esses bens à distribuição normal. Avaliações importadas aparecem com o selo **offline** e são identificadas no relatório PDF.

---

### Perfil Servidor

#### Tela de Avaliação

Ao fazer login, o servidor é direcionado automaticamente ao seu próximo bem pendente. A sidebar lateral lista todos os bens atribuídos com filtro por texto e toggle "Só pendentes".

#### Metodologias de Avaliação

Cada bem deve ser avaliado com uma das três metodologias disponíveis, selecionadas por radio buttons no topo do formulário:

---

**M1 – Pesquisa de mercado**

Pesquisa o bem em plataformas de e-commerce. Links de busca diretos para Mercado Livre, Amazon, Google Shopping e Buscapé são fornecidos automaticamente.

1. Clique no botão da plataforma desejada (abre em nova aba já com o nome do bem).
2. No campo **Preços encontrados**, registre cada valor localizado e clique em **+** (ou Enter).
3. O **Valor de Mercado** é calculado automaticamente como a média dos preços. O valor pode ser editado manualmente se necessário.
4. Annexe os prints da pesquisa (Ctrl+V, arrastar ou selecionar arquivo).
5. Opcionalmente, informe a **Referência do valor pesquisado** (logo acima da observação): se o preço encontrado é de um bem **novo e igual**, **novo e similar**, **usado e igual** ou **usado e similar**.
6. Clique em **Salvar e Próximo**.

---

**M2 – Acervo patrimonial**

Idêntica à M1 (inclusive a referência do valor pesquisado), mas voltada para consulta em acervos patrimoniais de referência. Os botões de busca em e-commerce são ocultados.

Ao escolher a M2, a tela consulta no SIGMAS (pela API do `api_sigmas`) os bens tombados a partir da data definida em **Configurações** (padrão: últimos 12 meses) com o mesmo nome de material (em qualquer Natureza de Despesa e mesmo com outro código de material), marca e modelo. Se não houver correspondência exata, traz os bens com o mesmo nome de material, com um aviso. Cada bem listado tem o botão **Usar**, que acrescenta o seu valor de aquisição aos preços. A consulta não está disponível na avaliação offline.

Na M2 não há prints e a referência do valor é sempre **Bem novo equivalente**. Os bens do acervo usados (NRP, quantidade de bens iguais, material, marca, modelo, ND, data de tombamento e valor de aquisição) ficam gravados na avaliação e aparecem no relatório PDF.

---

**M3 – Correção pelo IPCA**

Atualiza o valor contábil do bem desde a data de tombamento até hoje usando o IPCA acumulado.

1. O valor contábil e a data de tombamento aparecem para conferência.
2. Clique em **Buscar IPCA** — o sistema consulta automaticamente a API do Banco Central (série 433) e preenche o percentual acumulado.
3. O **Valor de Mercado** é calculado automaticamente: `valor_contábil × (1 + IPCA% / 100)`.
4. Se preferir conferir manualmente, use o link **Calculadora do Banco Central**.
5. Clique em **Salvar** (prints e referência do valor pesquisado não se aplicam a esta metodologia).

> M3 requer que o bem possua valor contábil e data de tombamento cadastrados.

---

#### Navegação

- **Anterior**: volta ao bem anterior
- **Pular**: avança para o próximo sem salvar
- **Refazer**: abre um modal para desfazer a avaliação atual. Se o bem pertence a um grupo com múltiplos similares avaliados, o modal oferece a opção de desfazer só este bem ou todos os similares do grupo
- A sidebar lista todos os bens com indicação visual de concluído (✓) ou pendente

#### Avaliação Offline

Para avaliar sem acesso à rede da Câmara (com acesso à internet), use o menu **Offline**:

1. **Baixar pacote offline** (ainda na rede): gera um `.zip` com:
   - `avaliacao.xlsx` — **uma linha por grupo** de bens idênticos pendentes. As colunas amarelas são para preencher: metodologia (M1/M2/M3), até 5 preços, valor de mercado (média automática, editável), referência do valor e observação. Cada linha traz links para Mercado Livre e Google Shopping e um pedido pronto para colar no Claude/ChatGPT/Gemini.
   - `prints/` — uma pasta por grupo (ex.: `prints/G0012 - CADEIRA .../`), onde devem ser salvos os 2 ou 3 prints da pesquisa. Não cole imagens dentro da planilha.
   - `LEIA-ME.txt` — resumo das instruções.
   - `TUTORIAL.html` — tutorial passo a passo com exemplos, que abre no navegador mesmo sem internet (também disponível pelo link **Ver o tutorial** na tela Offline).
2. Avalie fora do sistema. Para **M3** basta escolher "M3": o IPCA é buscado e o valor calculado na importação.
3. De volta à rede, compacte a pasta em `.zip` e envie em **Offline > Importar avaliações** (ou envie só a planilha, se não houver prints).
4. Confira a **prévia**: linhas prontas, com avisos (ex.: sem print, valor editado), com erro (ex.: M1 sem preço) e em conflito (grupo avaliado pelo sistema ou redistribuído nesse meio-tempo). Clique em **Gravar** para salvar as linhas válidas.

A importação pode ser feita em várias etapas: linhas em branco são ignoradas e linhas já importadas não são gravadas de novo. O limite de envio é 1 GB.

#### Alterar Senha

O servidor pode alterar sua própria senha acessando **Senha** na navbar.

---

## Avaliação em Grupo

Bens com mesmo tipo, material, marca e modelo diferem apenas pelo NRP. **Basta avaliar um único bem do grupo**: o sistema propaga automaticamente o mesmo valor de mercado para todos os demais.

Ao acessar um bem de grupo, um aviso indica quantos bens serão avaliados automaticamente ao salvar.

> Os bens principais (tipo vazio) e suas agregações (tipo = "Agregação") formam grupos separados. Avaliar um principal não propaga para as agregações e vice-versa.

---

## Estrutura de Arquivos

```
reavaliacao_bens/
├── app.py                  # Servidor Flask (ponto de entrada)
├── database.py             # Operações do banco de dados SQLite
├── excel_loader.py         # Importação das planilhas para o banco
├── excel_exporter.py       # Exportação dos resultados para Excel
├── pdf_report.py           # Geração do relatório PDF dos bens avaliados
├── backup.py               # Backup do banco + prints (local e pasta de rede)
├── offline_package.py      # Pacote de avaliação offline (download e importação)
├── sigmas_import.py        # Importação de bens do SIGMAS por ND (prévia e gravação) + consulta M2
├── sigmas_extracao.py      # Extração do Relatório genérico do SIGMAS para a PLANILHA MODELO
├── PLANILHA MODELO.xlsx    # Modelo das planilhas geradas pela extração do SIGMAS
├── gravacao_rel_extracao_bens.json # Gravação (Chrome) do passo a passo da extração
├── requirements.txt        # Dependências Python
│
├── planilhas_excel/        # Planilhas originais (NUNCA modificar)
├── planilhas_sigmas/       # Planilhas extraídas do SIGMAS (geradas; ignorado no git)
│
├── templates/
│   ├── base.html           # Layout base com navbar
│   ├── login.html
│   ├── admin/
│   │   ├── dashboard.html
│   │   ├── usuarios.html
│   │   ├── editar_usuario.html
│   │   ├── distribuir.html
│   │   ├── _importar_tabs.html # Abas da tela Importar
│   │   ├── importar_planilhas.html # Importar: aba Planilhas Excel
│   │   ├── sigmas.html         # Importar do SIGMAS: lista de NDs
│   │   ├── sigmas_previa.html  # Importar do SIGMAS: prévia da ND
│   │   ├── sigmas_excluir.html # Importar do SIGMAS: excluir a importação da ND
│   │   └── usuario_bens.html   # Bens de um servidor (admin)
│   └── servidor/
│       ├── avaliar.html        # Tela principal de avaliação
│       ├── offline.html        # Baixar pacote / importar avaliação offline
│       ├── offline_previa.html # Prévia da importação offline
│       └── minha_senha.html    # Alterar senha
│
├── static/
│   ├── tutorial_offline.html   # Tutorial da avaliação offline (vai no pacote)
│   ├── style.css
│   └── app.js              # Lógica de preços, IPCA, screenshots, metodologias
│
├── reavaliacao.db          # Banco de dados (gerado automaticamente)
├── screenshots/            # Prints salvos (gerado automaticamente)
├── output/                 # Excel exportados (gerado automaticamente)
├── offline_uploads/        # Importações offline aguardando confirmação (temporário)
└── backups/                # Zips de backup + backup_log.txt (gerado automaticamente)
```

---

## Informações Técnicas

| Item | Detalhe |
|---|---|
| Linguagem | Python 3.12 |
| Framework web | Flask 3.x |
| Banco de dados | SQLite (modo WAL) |
| Leitura/escrita de Excel | openpyxl |
| Processamento de imagens | Pillow |
| Geração de PDF | reportlab |
| Busca de IPCA | requests → API Banco Central (série 433) |
| Interface | Bootstrap 5 + JavaScript puro |
| Autenticação | Sessão server-side + hash werkzeug |
| Compatibilidade | Windows · Linux · macOS |

### Segurança

- Senhas armazenadas como hashes (werkzeug)
- Cada servidor só visualiza e avalia os bens atribuídos a ele
- As planilhas originais nunca são alteradas; a exportação sempre gera novos arquivos
- Ações administrativas sensíveis (desfazer avaliação) são registradas em `audit_log`
- Importação offline: só aceita pacotes do próprio servidor, só grava bens ainda atribuídos a ele e pendentes, lê o `.zip` sem extrair caminhos para o disco e valida cada imagem; uploads acima de 20 MB só são aceitos na rota de importação

### Rede Corporativa

Em ambientes com proxy de inspeção SSL (ex: rede interna da Câmara), a chamada à API do Banco Central usa `verify=False` para contornar certificados auto-assinados na cadeia corporativa.

### Backup

O arquivo `reavaliacao.db` e a pasta `screenshots/` contêm todos os dados do sistema. O script `backup.py` gera um `.zip` com um snapshot consistente do banco (seguro mesmo com o sistema em uso) e todos os prints, e:

- salva em `backups/` (local) e copia para a pasta de rede do SEREG;
- remove backups com mais de 30 dias nos dois destinos;
- registra cada execução em `backups/backup_log.txt`.

Formas de executar:

- **Manual pelo sistema:** botão **Backup Agora** no Dashboard do administrador.
- **Manual pelo terminal:** `python backup.py`
- **Automático (diário):** agende no Agendador de Tarefas do Windows, por exemplo:

```bat
schtasks /Create /TN "Backup Reavaliacao Bens" /SC DAILY /ST 19:00 ^
  /TR "python C:\caminho\para\reavaliacao_bens\backup.py"
```

> Se a pasta de rede estiver indisponível, o backup local é mantido e o aviso fica registrado no log.

---

## Dependências

```
flask       — framework web
openpyxl    — leitura e escrita de arquivos .xlsx
pillow      — processamento das imagens de comprovante
requests    — consulta à API do Banco Central (IPCA)
reportlab   — geração dos relatórios em PDF
```
