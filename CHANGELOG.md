# Changelog

Todos os cambios notáveis deste projeto serão documentados neste arquivo.

O formato é baseado em [Keep a Changelog](https://keepachangelog.com/pt-BR/1.0.0/),
e este projeto adota o [Versionamento Semântico](https://semver.org/lang/pt-BR/).

## [Não lançado]

### Adicionado
- Kanban da Revisão (`/review`) com as colunas Recebidas, Em análise e Decididas no mês, e triagem por arrastar-e-soltar (endpoint `POST /review/{id}/triage`)
- Edição inline de valor e categoria na lista e no detalhe da despesa, só pelo financeiro e só para despesas pendentes (endpoint `POST /expenses/{id}/edit`)
- Trilha de auditoria `access_log` e histórico de edições `expense_edits`
- Avisos (toasts) de confirmação e erro nas ações do kanban e da edição inline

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
