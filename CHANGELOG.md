# Changelog

Todos os cambios notáveis deste projeto serão documentados neste arquivo.

O formato é baseado em [Keep a Changelog](https://keepachangelog.com/pt-BR/1.0.0/),
e este projeto adota o [Versionamento Semântico](https://semver.org/lang/pt-BR/).

## [Não lançado]

### Removido
- Dockerfile: o deploy é local com Python e SQLite, gratuito, sem Docker e sem serviços pagos.

### Adicionado
- Flag `--host` no `serve` (padrão `127.0.0.1`): `--host 0.0.0.0` libera o acesso na rede local confiável; a allowlist de `Host` aceita somente o endereço configurado.
- Página `/admin/access-log` (só para o financeiro): consulta somente leitura da trilha de auditoria de acessos sensíveis (comprovantes, carteiras e exportações de CSV).
- `pip-audit` no CI e matriz de Python 3.11/3.12/3.13.
- Documentação de backup agendado gratuito (Agendador de Tarefas no Windows / cron no Linux).

### Corrigido
- Erro inesperado do SQLite agora devolve uma página de erro 500 em vez de derrubar a conexão.
- Limite de campos do multipart subiu de 12 para 20 (o formulário já usa 12).
- O front valida o esquema das URLs vindas do servidor antes de atribuir a `href`/`src` e redireciona para `/login` quando a sessão expira ao buscar a prévia.
- PDF com `/JS` órfão passa a ser rejeitado na verificação de estrutura.
- Endpoint `/health` sem autenticação removido (ninguém o consumia).

### Testes
- Mega-testes 1 e 16 divididos em testes menores nomeados por cenário; teste 13 usa data/hora fixa (15/11/2026, 12h).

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
