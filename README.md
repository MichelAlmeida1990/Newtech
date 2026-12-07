# NewTech · Operação local

## Estrutura do projeto

```
NewTech/
├── pyproject.toml          # Build, dependências e config de ferramentas
├── .env.example            # Template de variáveis de ambiente
├── Makefile                # Comandos padronizados (make test, make lint, etc.)
├── README.md
├── LICENSE
├── .gitignore
├── src/
│   └── newtech/
│       ├── __init__.py     # Versão do pacote
│       ├── __main__.py     # python -m newtech
│       ├── app.py          # Servidor HTTP e lógica de negócio
│       ├── receipts.py     # Validação de comprovantes (JPEG, PNG, PDF)
│       └── reporting.py    # Relatórios de fechamento e fusos horários
├── assets/
│   ├── newtech-identidade.jpeg
│   └── style.css
└── tests/
    └── test_app.py
```

## Instalação

Feche os servidores NewTech que estiverem rodando antes de mudar o banco. No PowerShell, dentro da pasta do projeto:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

## Migrar o banco

Use `migrate-local` uma vez quando já existir `newtech.sqlite3` nesta pasta. O comando copia o banco com a API de backup do SQLite, verifica a integridade e só então publica a cópia em `%LOCALAPPDATA%\NewTech\newtech.sqlite3`. A cópia não leva as sessões ativas. Entre novamente no app com as contas existentes.

```powershell
.\.venv\Scripts\python.exe -m newtech migrate-local
```

O banco antigo permanece na pasta do projeto. Depois de validar o banco em uso, trate a cópia antiga conforme a política de retenção da empresa, inclusive as cópias sincronizadas. Uma instalação nova usa o perfil local por padrão. Uma instalação com o banco antigo só muda de lugar após a migração. A variável `NEWTECH_DATABASE` permite escolher explicitamente o arquivo.

## Executar o servidor

```powershell
.\.venv\Scripts\python.exe -m newtech serve
```

Abra [o aplicativo local](http://127.0.0.1:8765).

## Navegar no painel

- **Visão geral** mostra saldo disponível, pendências, comprovantes em verificação e gastos aprovados do mês.
- **Carteiras** abre a lista pesquisável da equipe, com extrato e adiantamento na página de cada colaborador. **Carteira**, no perfil de colaborador, mostra apenas o próprio extrato.
- **Despesas** permite filtrar por status, categoria, data e comprovante, além de buscar pela descrição ou pelo número da despesa. O financeiro pode filtrar por colaborador e baixar o CSV da seleção.
- **Nova despesa** abre o lançamento no perfil de colaborador. **Fechamento** abre a conciliação por período no perfil financeiro.

Use **Buscar ou navegar** ou **Ctrl+K** para abrir os atalhos e pesquisar despesas por descrição ou número. Na lista, **Prévia** abre os dados do lançamento em um painel lateral. Feche com **Esc** ou pelo botão **Fechar prévia** para voltar à mesma lista.

Os atalhos de teclado funcionam fora de campos de texto: **G** seguido de **D** abre a Visão geral, **C** as Carteiras, **E** as Despesas, **R** as pendências de revisão, **F** o Fechamento (financeiro) e **N** a Nova despesa (colaborador). Pressione **?** para ver a lista completa de atalhos.

Ao navegar pelo menu e pela paginação, o app mostra um esqueleto da página enquanto o servidor responde, em vez de uma tela branca. Em **Nova despesa**, o cartão **Resumo ao vivo** atualiza o valor, o saldo após o lançamento e o reservado após o envio enquanto você digita — se o valor passar o saldo, o resumo avisa em vermelho. O comprovante pode ser arrastado para a zona tracejada, com as mesmas regras do envio normal (JPEG, PNG ou PDF até 5 MB); sem JavaScript, o campo de arquivo continua funcionando.

O gráfico da **Visão geral** mostra despesas aprovadas por data da despesa, em sete dias ou quatro semanas. Selecione uma coluna para abrir os lançamentos daquele intervalo.

Ao revisar uma despesa, os filtros e a página da fila são preservados. A confirmação exibe o comprovante JPEG ou PNG verificado junto aos dados. O link da imagem abre o arquivo em tamanho original.

Para corrigir uma despesa reprovada ou estornada, abra o lançamento em **Despesas** e selecione **Corrigir e reenviar**. O formulário mostra a justificativa do financeiro e recupera os dados anteriores. Revise os campos e anexe um comprovante. O novo envio volta para conferência e reserva o valor corrigido. As duas despesas ficam vinculadas no histórico e o CSV do financeiro inclui o ID da despesa original.

## Trocar a senha do financeiro

No menu da conta, clique em **Alterar senha**, informe a senha atual e confirme a nova. A senha deve ter pelo menos 8 caracteres. Ao salvar, o app encerra as sessões existentes dessa conta.

Se você não se lembra da senha atual, use o PowerShell na pasta do projeto:

```powershell
.\.venv\Scripts\python.exe -m newtech change-password financeiro@newtech.local
```

Digite a nova senha duas vezes. Ela deve ter pelo menos 8 caracteres e fica oculta durante a digitação. O comando encerra as sessões existentes dessa conta.

## Comprovantes

Para o piloto, use JPEG ou PNG de até 5 MB. Fotos novas são verificadas, decodificadas e regravadas sem metadados. PDFs e arquivos do banco antigo aguardam verificação. Enquanto estiverem aguardando, o download e a aprovação ficam bloqueados.

Em dispositivos com tela sensível ao toque, **Tirar foto** solicita a câmera traseira. O formulário permite conferir a prévia de uma foto antes de enviar. Para combustível, preencha a placa e o hodômetro em quilômetros. Para compra de material, informe a obra ou o centro de custo.

O painel financeiro informa o ID a verificar. No ambiente virtual e na máquina que guarda o banco, execute:

```powershell
.\.venv\Scripts\python.exe -m newtech verify-receipt 123
```

Troque `123` pelo ID exibido. Para PDFs a verificação exige que o Microsoft Defender aceite a análise local e que o parser aceite a estrutura. Em caso de erro, o arquivo continua em quarentena. O PDF liberado é o arquivo original. Se a verificação estiver indisponível, reprove com justificativa e solicite uma foto do comprovante.

## Fechamento e estorno

O menu **Fechamento** mostra saldo inicial, adiantamentos, despesas aprovadas, ajustes e saldo final por colaborador. O CSV usa o ID do colaborador e separador ponto e vírgula. O período segue a data da movimentação registrada no extrato em São Paulo. Despesas ainda pendentes ficam visíveis na carteira, no saldo reservado.

Um estorno integral exige motivo e saldo disponível suficiente. O app registra outro lançamento vinculado ao crédito original.

O financeiro também pode estornar uma despesa aprovada. O ajuste devolve o valor à carteira, registra o motivo e o responsável e aparece como **Ajustes** no fechamento. O lançamento de aprovação fica no extrato e a despesa passa a aparecer como **Estornada**.

## Backup e restauração

Escolha uma pasta privada, fora da sincronização e com acesso limitado. Use um nome novo em cada cópia:

```powershell
$origem = Join-Path $env:LOCALAPPDATA 'NewTech\backup-01.sqlite3'
$restaurado = Join-Path $env:LOCALAPPDATA 'NewTech\restaurado-01.sqlite3'
.\.venv\Scripts\python.exe -m newtech backup $origem
.\.venv\Scripts\python.exe -m newtech restore $origem $restaurado
```

Confira a restauração em uma instância separada antes de adotá-la como banco principal. O comando de restauração exige um destino novo.

## Testes

```powershell
.\.venv\Scripts\python.exe -m pytest
```

Ou com Make:

```powershell
make test
```

## Qualidade de código

```powershell
make lint      # ruff + mypy
make format    # ruff format
```

A configuração local atende somente em loopback. Uma publicação em rede exige configuração de produção com HTTPS, políticas de sessão e MFA para o financeiro.
