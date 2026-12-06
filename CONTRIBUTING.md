# Contribuindo

Obrigado por considerar contribuir com o NewTech!

## Começando

1. Faça um fork do repositório
2. Crie uma branch para sua feature (`git checkout -b feature/sua-feature`)
3. Instale as dependências de desenvolvimento:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -e ".[dev]"
   ```

4. Execute os testes:

   ```powershell
   .\.venv\Scripts\python.exe -m pytest
   ```

5. Execute o linter:

   ```powershell
   .\.venv\Scripts\python.exe -m ruff check src/ tests/
   .\.venv\Scripts\python.exe -m mypy src/
   ```

## Padrões de código

- Use type hints sempre que possível
- Siga o estilo enforcado pelo `ruff` e `mypy`
- Escreva testes para novas funcionalidades
- Mantenha funções pequenas e com responsabilidade única

## Commits

Use mensagens de commit descritivas no estilo:

```
feat: adiciona endpoint de health check
fix: corrige carregamento de variáveis de ambiente
docs: atualiza README com instruções de deploy
```

## Relatório de problemas

Abra uma issue descrevendo o problema, passos para reproduzir e comportamento esperado.
