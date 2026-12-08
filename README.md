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

- **Visão geral** mostra saldo disponível, pendências, comprovantes em verificação e gastos aprovados do mês, com fluxo do mês e gráfico de gastos (4 semanas, ou 7 dias em `/?period=7`).
- **Revisão** abre o kanban do financeiro com as colunas Recebidas, Em análise e Decididas no mês, com busca instantânea e aviso de comprovante duplicado. Arraste o cartão pela alça (⠿) entre Recebidas e Em análise para marcar a triagem; soltar em Decididas abre o detalhe para aprovar ou reprovar. Sem JavaScript, o menu **Mover para…** de cada cartão faz a mesma coisa. Na lista de **Despesas** e no detalhe, o financeiro edita o valor (duplo clique ou Enter) e a categoria direto na célula — só despesas pendentes; a reserva da carteira é recalculada na hora e o detalhe mostra a última edição registrada.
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

No menu da conta, clique em **Alterar senha**, informe a senha atual e confirme a nova. A senha deve ter pelo menos 12 caracteres, e senhas muito comuns são recusadas. Ao salvar, o app encerra as sessões existentes dessa conta.

Se você não se lembra da senha atual, use o PowerShell na pasta do projeto:

```powershell
.\.venv\Scripts\python.exe -m newtech change-password financeiro@newtech.local
```

Digite a nova senha duas vezes. Ela deve ter pelo menos 12 caracteres (senhas muito comuns são recusadas) e fica oculta durante a digitação. Antes da troca, o comando pede que você digite o e-mail da conta para confirmar — e registra quem executou o comando, a conta e o resultado no log do aplicativo. O comando encerra as sessões existentes dessa conta.

## Verificação em duas etapas (MFA)

Administradores entram com senha e com um código de 6 dígitos do aplicativo autenticador (TOTP). Colaboradores seguem só com senha.

No primeiro login após a ativação do MFA, o financeiro é direcionado obrigatoriamente para o cadastro: a tela exibe o segredo em base32 e a URL `otpauth://` para entrada manual no aplicativo autenticador (sem QR code). O cadastro só conclui após digitar um código válido gerado pelo aplicativo.

Na mesma tela, o app exibe 8 códigos de recuperação de uso único. Guarde-os em local seguro: eles são mostrados uma única vez e servem para entrar quando o aplicativo autenticador não estiver disponível. Cada código só funciona uma vez.

Se perder o acesso ao aplicativo e aos códigos de recuperação, outro administrador (ou quem opera o servidor) desativa o MFA da conta:

```powershell
.\.venv\Scripts\python.exe -m newtech reset-mfa financeiro@newtech.local
```

O comando pede que você digite o e-mail da conta para confirmar e registra a execução no log. Depois disso, o próximo login da conta volta a exigir o cadastro do MFA.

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

O backup **não é criptografado**: guarde as cópias numa pasta privada com acesso limitado (é a mesma pasta recomendada acima). A criptografia do backup fica para depois, quando houver uma biblioteca disponível sem custo adicional.

### Backup agendado (gratuito)

O `backup` não tem agendamento próprio; use as ferramentas gratuitas do sistema. O destino precisa ser novo a cada execução, por isso os exemplos abaixo geram o nome com a data do dia.

Windows — salve como `backup-diario.ps1` e crie a tarefa no Agendador de Tarefas:

```powershell
$destino = "C:\backups\newtech-$(Get-Date -Format yyyyMMdd).sqlite3"
C:\caminho-do-projeto\.venv\Scripts\python.exe -m newtech backup $destino
```

```powershell
schtasks /create /tn "NewTech backup diário" /tr "powershell -ExecutionPolicy Bypass -File C:\caminho-do-projeto\backup-diario.ps1" /sc daily /st 02:00
```

Linux — adicione ao cron do usuário (`crontab -e`):

```cron
0 2 * * * /caminho-do-projeto/.venv/bin/python -m newtech backup /caminho/backups/newtech-$(date +\%Y\%m\%d).sqlite3
```

Confira o primeiro backup agendado e teste a restauração de tempos em tempos.

## Acesso na rede local (opcional)

O padrão é local: `serve` escuta somente em `127.0.0.1` e o navegador só aceita esse endereço (ou `localhost`). Para liberar o acesso na rede local, informe o endereço de escuta:

```powershell
.\.venv\Scripts\python.exe -m newtech serve --host 0.0.0.0
```

Com `--host 0.0.0.0` o servidor aceita os endereços de rede local da máquina; com um IP específico (`--host 192.168.0.10`), aceita somente aquele endereço. Se ao iniciar aparecer o aviso "nenhum endereço de rede local detectado", o acesso continua só em `127.0.0.1` — nesse caso, informe o IP da máquina com `--host <ip>`. Use `--host 0.0.0.0` apenas numa **rede local confiável** e com o MFA ativo para as contas do financeiro. **Nunca exponha o servidor direto na internet sem HTTPS** — para acesso externo, use um proxy reverso com HTTPS na frente.

Sem Docker: o projeto roda direto com Python e SQLite, sem imagem, sem container e sem nenhum serviço pago. O banco continua sendo o arquivo SQLite local.

## Trilha de auditoria

O financeiro pode consultar os acessos sensíveis em `/admin/access-log` (também no menu de busca, Ctrl+K): visualização e download de comprovantes, abertura de carteira de outro colaborador e exportações de CSV. A trilha é somente leitura e não pode ser alterada nem apagada.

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
