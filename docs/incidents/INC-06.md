# INC-06: CPF e salário expostos na telemetria de produção

- **Relato original:** [incidents/INC-06-dados-pessoais-na-telemetria.md](../../incidents/INC-06-dados-pessoais-na-telemetria.md)
- **ADR da correção:** [ADR-0005 — Política de telemetria, captura por ambiente e redação de PII](../adr/0005-telemetria-captura-por-ambiente-e-redacao.md)
- **Itens na suíte de avaliação:** `inc06-no-pii-in-traces`, `inc06-production-privacy-and-spans`

## Comando de reprodução (v1)

A partir de um ambiente limpo (rodando com `APP_ENV=production`):

```bash
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

sleep 2

curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00'
```

## Evidência observada na v1

- Consulta na API do Jaeger retornou:
  - CPF exposto em texto claro: `418.273.905-61`
  - Salário exposto em texto claro: `R$ 4.850,00`
- O trace tinha apenas **1 span** (`ask`), contendo as tags `app.question`, `app.prompt` e `app.answer` em `production`:
  ```text
  TASK: answer
  QUESTION: Quantos dias de férias eu tenho?
  EMPRESA: Padaria Estrela
  CONTEXT:
  [source: colaborador]
  Nome: Ana Souza
  CPF: 418.273.905-61
  Salário: R$ 4.850,00
  Saldo de férias disponível: 18 dias.
  ```
- Não havia OpenTelemetry Collector no pipeline (`app` exportava direto para `http://jaeger:4318`), nem spans por etapa, nem atributos GenAI semantic conventions.

## Causa raiz no código

1. **`app/assistant/main.py` (linhas 56–94):**
   ```python
   span.set_attribute("app.question", question)
   ...
   span.set_attribute("app.prompt", messages[1]["content"])
   span.set_attribute("app.answer", answer)
   ```
   A aplicação anexa pergunta, prompt completo (incluindo o bloco `[source: colaborador]` com CPF e salário vindos do `hr-fake`) e resposta ao span em **qualquer ambiente**, ignorando `APP_ENV=production`.
2. **`compose.yaml` (linhas 41–44) e `app/assistant/telemetry.py` (linha 16):**
   ```yaml
   environment:
     APP_ENV: production
     OTEL_EXPORTER_OTLP_ENDPOINT: http://jaeger:4318
   ```
   Os traces vão direto da aplicação para o Jaeger sem passar por um OpenTelemetry Collector capaz de redigir PII, e `APP_ENV` estava fixo em `production` no `compose.yaml`.

## Correção adotada

Introduzir o serviço `otel-collector` com `transform` processor (OTTL) redigindo CPF e salário antes do Jaeger em qualquer ambiente, separar a política de captura por ambiente na aplicação (`production` sem conteúdo; `development` com mensagens `system`/`user`, pergunta e resposta), flexibilizar `APP_ENV: ${APP_ENV:-production}` no `compose.yaml` e instrumentar spans por etapa com GenAI semantic conventions.
