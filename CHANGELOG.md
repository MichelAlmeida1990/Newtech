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
- Segunda aprovação para despesas acima de R$ 1.000,00: a primeira aprovação registra o aprovador e a despesa só é efetivada quando um segundo administrador, diferente do primeiro, aprova
- Trilha de auditoria de leitura/download (`access_log`): visualização e download de comprovantes, abertura de carteira alheia por administrador e exportações de CSV
- Verificação em duas etapas (MFA) com TOTP (RFC 6238) para administradores: cadastro obrigatório no primeiro login, 8 códigos de recuperação de uso único e comando `reset-mfa` para reemitir o acesso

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
