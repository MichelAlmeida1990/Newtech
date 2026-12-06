# Changelog

Todos os cambios notáveis deste projeto serão documentados neste arquivo.

O formato é baseado em [Keep a Changelog](https://keepachangelog.com/pt-BR/1.0.0/),
e este projeto adota o [Versionamento Semântico](https://semver.org/lang/pt-BR/).

## [Não lançado]

### Adicionado
- Segunda aprovação para despesas acima de R$ 1.000,00: a primeira aprovação registra o aprovador e a despesa só é efetivada quando um segundo administrador, diferente do primeiro, aprova
- Trilha de auditoria de leitura/download (`access_log`): visualização e download de comprovantes, abertura de carteira alheia por administrador e exportações de CSV

### Alterado
- Senha mínima de 8 para 12 caracteres, com bloqueio de senhas comuns
- Log em arquivo com rotação (5 MB por arquivo, 5 backups)
- PDF com espaços em branco ou BOM antes do marcador `%PDF-` agora é aceito
- `closing_rows` valida e normaliza os limites do período em vez de comparar texto sem validar o formato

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
