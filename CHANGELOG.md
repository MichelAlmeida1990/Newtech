# Changelog

Todos os cambios notáveis deste projeto serão documentados neste arquivo.

O formato é baseado em [Keep a Changelog](https://keepachangelog.com/pt-BR/1.0.0/),
e este projeto adota o [Versionamento Semântico](https://semver.org/lang/pt-BR/).

## [Não publicado]

### Adicionado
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
- Cascata do fluxo no Fechamento (Saldo inicial → Adiantamentos → Despesas
  aprovadas → Ajustes → Saldo final)
- Gráfico de gastos com padrão de 4 semanas e opção de 7 dias (`/?period=7`)

### Alterado
- Correção do seletor de regras do ruff no `pyproject.toml` (`PI` → `PIE`) e
  remoção da opção `profile` do isort, incompatível com o ruff 0.9.0 pinado —
  sem isso o `ruff check` não executava nem na main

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
