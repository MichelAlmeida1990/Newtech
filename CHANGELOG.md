## [Não lançado]

### Adicionado
- Aviso de comprovante duplicado na página de revisão, antes de aprovar (o aviso já existia só no detalhe da despesa).
- Registro em log de cada execução do `change-password` (operador do SO, conta alvo e resultado) e confirmação digitada do e-mail da conta antes da troca.
- Testes das defesas: sessão expirada, POST com origem estrangeira, bloqueio após tentativas de login, traversal em `/assets/` e `/attachment/`, comprovantes corrompidos e entradas hostis de SQL.
- WAL (`PRAGMA journal_mode=WAL`) nas conexões com o banco, para reduzir a contenção de escritores.
- Segunda aprovação para despesas acima de R$ 1.000,00: a primeira aprovação registra o aprovador e a despesa só é efetivada quando um segundo administrador, diferente do primeiro, aprova
- Trilha de auditoria de leitura/download (`access_log`): visualização e download de comprovantes, abertura de carteira alheia por administrador e exportações de CSV
- Verificação em duas etapas (MFA) com TOTP (RFC 6238) para administradores: cadastro obrigatório no primeiro login, 8 códigos de recuperação de uso único e comando `reset-mfa` para reemitir o acesso
- Flag `--host` no `serve` (padrão `127.0.0.1`): `--host 0.0.0.0` libera o acesso na rede local confiável; a allowlist de `Host` aceita somente o endereço configurado.
- Página `/admin/access-log` (só para o financeiro): consulta somente leitura da trilha de auditoria de acessos sensíveis (comprovantes, carteiras e exportações de CSV).
- Documentação de backup agendado gratuito (Agendador de Tarefas no Windows / cron no Linux).

- Layout v2 — "Um RD Station mais sofisticado" (Fase A): topbar escura com menu
  superior, tokens Tangram (azul #1D63FF, DM Sans, âmbar #F2BF4E como cor do
  dinheiro), big numbers e navegação inferior no mobile
- Fonte DM Sans vendorizada em `assets/style.css` como data URI (OFL, fonte
  variável — um arquivo por subconjunto cobre todos os pesos; o app continua
  funcionando offline, sem CDN). Os woff2 vão embutidos no CSS porque o
  conector GitHub não transporta arquivos binários no push.
- Página de Revisão em kanban (Recebidas, Em análise, Decididas) para o
  perfil financeiro, com aviso de comprovante duplicado na fila
- Busca e filtro instantâneo nas listas de Despesas e Revisão, sem recarregar
  a página (com fallback para o filtro do servidor sem JavaScript)
- KPIs animados na carga do dashboard (contagem progressiva, com valor
  estático sem JavaScript e respeito a `prefers-reduced-motion`)
- Toasts de confirmação e erro no lugar das mensagens estáticas de operação
- Triagem no kanban por arrastar-e-soltar (endpoint `POST /review/{id}/triage`, idempotente) e edição inline de valor e categoria na lista e no detalhe da despesa, só pelo financeiro e só para despesas pendentes (endpoint `POST /expenses/{id}/edit`)
- Registros em `access_log` das ações de triagem e edição inline, e histórico de edições em `expense_edits` (imutável, com trigger)
- Cascata do fluxo no Fechamento (Saldo inicial → Adiantamentos → Despesas
  aprovadas → Ajustes → Saldo final)
- Gráfico de gastos com padrão de 4 semanas e opção de 7 dias (`/?period=7`)

### Alterado
- `requirements.txt` agora inclui `python-dotenv==1.0.1`, como o `pyproject.toml`.
- `make lint` também verifica a formatação (`ruff format --check`).
- Senha mínima de 8 para 12 caracteres, com bloqueio de senhas comuns
- Log em arquivo com rotação (5 MB por arquivo, 5 backups)
- PDF com espaços em branco ou BOM antes do marcador `%PDF-` agora é aceito
- `closing_rows` valida e normaliza os limites do período em vez de comparar texto sem validar o formato

### Removido
- Migrações Alembic (`src/newtech/migrations/` e `src/newtech/alembic.ini`): órfãs, quebradas e sem uso — o esquema do banco vive inline no `app.py` (SCHEMA + `executescript`). O `alembic.ini` também expunha um caminho pessoal no OneDrive.
- `src/newtech/config.py`: código morto duplicado (o `app.py` nunca usava o `settings` importado; o `logger.py` passou a resolver a raiz do projeto diretamente).
- `tests/conftest.py`: fixtures nunca usadas, com schema divergente do real.
- Linha `NEWTECH_PORT` do `.env.example`: ninguém lia essa variável; a porta vem da opção `--port` do `serve`.
- Dockerfile: o deploy é local com Python e SQLite, gratuito, sem Docker e sem serviços pagos.

### Corrigido
- Erro inesperado do SQLite agora devolve uma página de erro 500 em vez de derrubar a conexão.
- Limite de campos do multipart subiu de 12 para 20 (o formulário já usa 12).
- O front valida o esquema das URLs vindas do servidor antes de atribuir a `href`/`src` e redireciona para `/login` quando a sessão expira ao buscar a prévia.
- PDF com `/JS` órfão passa a ser rejeitado na verificação de estrutura.
- Endpoint `/health` sem autenticação removido (ninguém o consumia).

### Testes
- Mega-testes 1 e 16 divididos em testes menores nomeados por cenário; teste 13 usa data/hora fixa (15/11/2026, 12h).

## [Não lançado]

### Adicionado
- Resumo ao vivo no formulário de Nova despesa: valor, saldo após o lançamento e reservado após o envio atualizados enquanto digita, com aviso quando o valor passa o saldo
- Upload de comprovante por arrastar-e-soltar na zona tracejada, com as mesmas regras do servidor (JPEG, PNG ou PDF até 5 MB) e prévia da foto
- Atalhos de teclado: G + D/C/E/R/F/N para navegar e ? para ver a lista completa de atalhos
- Skeleton loading na navegação entre páginas e na paginação, com aviso quando o servidor demora mais de 3 s

## [1.0.0] - 2026-11-27

### Adicionado
- Sistema de gestão de despesas corporativas local
- Autenticação com PBKDF2-SHA256 (600k iterações)
- Proteção CSRF e verificação de origem
- Upload e verificação de comprovantes (JPEG, PNG, PDF via Microsoft Defender)
- Fechamento de período com exportação CSV
- Estorno de créditos
- Backup e restauração verificados de banco SQLite
- Migração de banco legado para perfil local
- Rate limiting em endpoints de escrita
- Logs estruturados (arquivo + console)
- Layout moderno e responsivo

### Alterado
- Refatoração de layout para design moderno (CSS reescrito)
- Estrutura `src/` com pacote instalável
- Configuração centralizada em `config.py`
- Logs em arquivo `logs/newtech.log` e console
