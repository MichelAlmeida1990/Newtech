# Changelog

Todos os cambios notáveis deste projeto serão documentados neste arquivo.

O formato é baseado em [Keep a Changelog](https://keepachangelog.com/pt-BR/1.0.0/),
e este projeto adota o [Versionamento Semântico](https://semver.org/lang/pt-BR/).

## [Não lançado]

### Adicionado
- Aviso de comprovante duplicado na página de revisão, antes de aprovar (o aviso já existia só no detalhe da despesa).
- Registro em log de cada execução do `change-password` (operador do SO, conta alvo e resultado) e confirmação digitada do e-mail da conta antes da troca.
- Testes das defesas: sessão expirada, POST com origem estrangeira, bloqueio após tentativas de login, traversal em `/assets/` e `/attachment/`, comprovantes corrompidos e entradas hostis de SQL.
- WAL (`PRAGMA journal_mode=WAL`) nas conexões com o banco, para reduzir a contenção de escritores.

### Alterado
- `requirements.txt` agora inclui `python-dotenv==1.0.1`, como o `pyproject.toml`.
- `make lint` também verifica a formatação (`ruff format --check`).

### Removido
- Migrações Alembic (`src/newtech/migrations/` e `src/newtech/alembic.ini`): órfãs, quebradas e sem uso — o esquema do banco vive inline no `app.py` (SCHEMA + `executescript`). O `alembic.ini` também expunha um caminho pessoal no OneDrive.
- `src/newtech/config.py`: código morto duplicado (o `app.py` nunca usava o `settings` importado; o `logger.py` passou a resolver a raiz do projeto diretamente).
- `tests/conftest.py`: fixtures nunca usadas, com schema divergente do real.
- Linha `NEWTECH_PORT` do `.env.example`: ninguém lia essa variável; a porta vem da opção `--port` do `serve`.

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
