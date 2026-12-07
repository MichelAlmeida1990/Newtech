# Changelog

Todos os cambios notáveis deste projeto serão documentados neste arquivo.

O formato é baseado em [Keep a Changelog](https://keepachangelog.com/pt-BR/1.0.0/),
e este projeto adota o [Versionamento Semântico](https://semver.org/lang/pt-BR/).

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
