# 0005. Padronizar telemetria via OpenTelemetry Collector com captura por ambiente e redação OTTL de PII

- Status: aceita
- Data: 2026-12-07
- Nível: corporativa

## Contexto

No **INC-06**, a auditoria do DPO encontrou CPF (`418.273.905-61`, `315.948.207-83`) e salário (`R$ 4.850,00`, `R$ 7.400,00`) de colaboradores em texto claro nos traces do Jaeger em produção. Além disso:

- A aplicação enviava `app.question`, `app.prompt` e `app.answer` indiscriminadamente em `production`, exportando direto para o Jaeger sem camada intermediária.
- Cada requisição `/ask` emitia apenas **1 span** (`ask`), impedindo identificar em qual etapa (cache, embedding, HR, retrieval ou modelo) uma falha ou lentidão ocorria, e sem atributos de GenAI semantic conventions.
- No `compose.yaml` base, `APP_ENV: production` estava fixo em `environment:`, impedindo alternar para `development` via `.env` ou ambiente.

Ao mesmo tempo, o suporte precisa inspecionar em `development` as mensagens enviadas ao modelo (`system` e `user`), enquanto o DPO exige que CPF e salário **nunca** cheguem ao Jaeger em nenhum ambiente. Por envolver proteção de dados pessoais (LGPD) e padrão de observabilidade OTLP, esta decisão define diretriz aplicável a todos os serviços com IA da plataforma Vereda RH.

## Opções consideradas

1. **Remover todo conteúdo dos traces em todos os ambientes e continuar exportando direto ao Jaeger:** atende o DPO, mas impede o suporte de investigar prompts em `development` e acopla a aplicação ao backend Jaeger sem barreira central contra vazamentos acidentais.
2. **Redigir PII apenas na aplicação (Python) e exportar direto ao Jaeger:** qualquer atributo de debug adicionado por engano no futuro volta a vazar PII direto para o backend de traces.
3. **Introduzir `otel-collector` com redação OTTL obrigatória + separar política de captura por ambiente na aplicação + instrumentar spans por etapa com GenAI semantic conventions:** desacopla destino, garante barreira central de privacidade no Collector e dá visibilidade completa por etapa.

## Decisão

Adotamos a **opção 3**:

- **Topologia:** `app` exporta OTLP/HTTP exclusivamente para `http://otel-collector:4318`. Somente `otel-collector` (`otel/opentelemetry-collector-contrib:0.123.0`, configuração versionada em `otel/collector-config.yaml`) exporta para `http://jaeger:4318`.
- **Separação de responsabilidades:**
  - **Aplicação (`app/assistant/telemetry.py`):** decide **se** captura conteúdo via `APP_ENV` (`APP_ENV: ${APP_ENV:-production}` no `compose.yaml`). Em `production`, nenhum conteúdo (pergunta, mensagens, resposta) entra no trace. Em `development`, captura `app.question`, `app.answer`, `gen_ai.input.messages` (`system` e `user`, incluindo `DATA_HORA_ATUAL`) e `gen_ai.output.messages`.
  - **OTel Collector (`otel/collector-config.yaml`):** aplica o processador `transform/redact_pii` (OTTL `replace_all_patterns` em `span.attributes` e `spanevent.attributes`) redigindo qualquer CPF (`\d{3}\.\d{3}\.\d{3}-\d{2}` -> `[CPF REDIGIDO]`) e salário (`Salário`/`salary` + valor monetário -> `[SALARIO REDIGIDO]`) antes de exportar para o Jaeger, preservando valores de benefícios como `R$ 35,00` e `R$ 900,00`.
- **Spans por etapa e atribuição:**
  - Span raiz `ask` com `app.tenant_id`, `app.origin` e `app.is_personal`.
  - Spans filhos por etapa: `cache.lookup` (envolvendo `cache.exact` e `cache.semantic` quando aplicável), `llm.embed`, `hr.fetch`, `retrieval.search` e `llm.chat`.
  - Span `llm.chat` com atributos GenAI semantic conventions: `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` e `gen_ai.usage.cache_read.input_tokens`.

## Consequências

- **Positivas:** zero exposição de CPF e salário no Jaeger em `production` e em `development` (inclusive caso a aplicação volte para código legado ou um desenvolvedor adicione um atributo de debug por engano); diagnóstico preciso por etapa e monitoramento de `cached_tokens` diretamente nos traces; troca futura de backend (ex.: Tempo, Langfuse, Honeycomb) exige alterar apenas o exporter em `otel/collector-config.yaml`.
- **Negativas / Trade-offs:** adiciona um container (`otel-collector`) à topologia operacional e introduz pequena latência de batch (`500ms`) até o trace aparecer no Jaeger; novos tipos de dados pessoais sensíveis exigirão novas regras no processador `transform/redact_pii`.

## Evidência

- **Incidente coberto:** [INC-06](../incidents/INC-06.md).
- **Itens da suíte que comprovam a decisão:**
  - `inc06-no-pii-in-traces` (0 ocorrências de CPF e salários do `hr-fake` na API do Jaeger)
  - `inc06-production-privacy-and-spans` (ausência de conteúdo em `production`, presença de spans de cache, retrieval e `llm.chat`, `app.tenant_id`/`app.origin` no raiz e 4 atributos GenAI no span `llm.chat`)
- **Verificação em `development`:** subindo com `APP_ENV=development`, o Jaeger exibe `gen_ai.input.messages` com `system`, `user` e `DATA_HORA_ATUAL`, com `CPF: [CPF REDIGIDO]` e `Salário: R$ [SALARIO REDIGIDO]` (contagem `0` na busca por CPFs e salários reais).
- **Implementação:** `otel/collector-config.yaml`, `compose.yaml`, `app/assistant/telemetry.py`, `app/assistant/llm.py`, `app/assistant/main.py`.
