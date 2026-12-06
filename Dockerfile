FROM python:3.11-slim AS builder

WORKDIR /app

# Instalar dependências de sistema
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    gcc \
    && rm -rf /var/lib/apt/lists/*

# Instalar dependências Python
COPY pyproject.toml ./
RUN pip install --no-cache-dir --upgrade pip setuptools wheel && \
    pip install --no-cache-dir -e ".[dev]"

FROM python:3.11-slim

WORKDIR /app

# Criar usuário não-root
RUN groupadd -r newtech && useradd -r -g newtech -m newtech

# Instalar dependências de runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Copiar pacote instalado do builder
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Copiar código fonte
COPY src/newtech src/newtech
COPY pyproject.toml README.md .env.example .gitignore ./

# Criar diretórios necessários
RUN mkdir -p logs && chown -R newtech:newtech /app

USER newtech

EXPOSE 8765

CMD ["python", "-m", "newtech", "serve"]
