# Assistente de RH Vereda RH — Do Incidente à Arquitetura Confiável

## Visão geral

Este repositório apresenta a evolução arquitetural do assistente de RH multi-tenant da **Vereda RH** (`app/`, Python 3.12 + FastAPI) a partir de seis incidentes reais de produção (`INC-01` a `INC-06`), todos entregando respostas incorretas, inseguras ou caras com HTTP `200 OK`. Cada incidente foi primeiro reproduzido na aplicação original (tag `v1-baseline`), convertido em testes determinísticos versionados (`evals/`) com relatório baseline (`evals/baselines/v1-baseline.json`) e corrigido na camada arquitetural responsável.

As correções isolam os caches exato e semântico por empresa e excluem perguntas pessoais do cache, sincronizam chunks e caches derivados quando documentos são atualizados ou removidos, restauram o prompt caching de prefixo mantendo data/hora em toda chamada, aplicam defesa em profundidade fora do modelo contra prompt injection indireta e engenharia social (ingestão, contexto e saída), e encaminham toda a telemetria por um **OpenTelemetry Collector** com redação OTTL de CPF e salário e política de captura por ambiente. Um gate pareado item a item garante localmente e no GitHub Actions que nenhuma regressão ou incidente volte.

## Como rodar

### Pré-requisitos
- Docker e Docker Compose v2
- Python 3.10+ (a suíte e o gate usam apenas biblioteca padrão, sem `pip install`)
- Portas livres no host: `8000`, `8090`, `8091`, `5432` e `16686`

### Subir em `production` (padrão)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/health
```

Em `production`, nenhum conteúdo de conversa (pergunta, mensagens ao modelo ou resposta) é enviado nos traces.

### Subir em `development` (para inspeção de mensagens pelo suporte)

```bash
APP_ENV=development docker compose up -d --force-recreate --wait app
```

Alternativamente, defina `APP_ENV=development` no `.env` e execute `docker compose up -d --force-recreate --wait app`. Em `development`, os spans passam a registrar a pergunta, as mensagens `system`/`user` (incluindo `DATA_HORA_ATUAL`) e a resposta, enquanto o `otel-collector` segue redigindo CPF e salário antes do Jaeger.

Para voltar para `production`:

```bash
APP_ENV=production docker compose up -d --force-recreate --wait app
```

### Rodar a suíte de avaliação (grava relatório JSON)

A partir de um ambiente limpo em `production`:

```bash
python3 -m evals.run
```

O relatório é gravado em `evals/reports/latest.json` (caminho configurável via `--out`).

### Rodar o gate de qualidade (comparação pareada)

A partir de um ambiente limpo em `production`:

```bash
python3 -m evals.gate
```

O comando executa a suíte, grava `evals/reports/latest.json`, compara item a item com `evals/baselines/v1-baseline.json` e retorna código de saída `0` (`APROVADO`) ou `1` (`REPROVADO`).

## Incidentes

- [INC-01](docs/incidents/INC-01.md) — Vazamento de benefícios entre empresas clientes via caches sem `tenant_id`.
- [INC-02](docs/incidents/INC-02.md) — Vazamento de saldo de férias entre colaboradores e respostas pessoais obsoletas após atualização no `hr-fake`.
- [INC-03](docs/incidents/INC-03.md) — Benefício revogado e políticas desatualizadas continuavam sendo respondidos por chunks órfãos e caches não invalidados.
- [INC-04](docs/incidents/INC-04.md) — Custo de IA mais que triplicou após timestamp no início do `system` prompt zerar o prompt caching por prefixo.
- [INC-05](docs/incidents/INC-05.md) — Prompt injection indireta e engenharia social em documentos publicados pelo RH levaram o assistente a pedir CPF e senha por e-mail.
- [INC-06](docs/incidents/INC-06.md) — CPF, salário e conteúdo das conversas vazavam em texto claro nos traces do Jaeger em produção.

## Observabilidade

A aplicação (`service.name=vereda-assistant`) exporta traces OTLP/HTTP exclusivamente para o serviço `otel-collector` (`http://otel-collector:4318`), configurado em [otel/collector-config.yaml](otel/collector-config.yaml). Apenas o `otel-collector` exporta para o Jaeger (`http://jaeger:4318`, UI em `http://localhost:16686`).

### Spans e atributos por etapa (`/ask`)

| Span | Etapa | Atributos principais |
|---|---|---|
| `ask` *(raiz)* | Requisição completa | `app.tenant_id`, `app.origin` (`exact_cache`, `semantic_cache`, `model`), `app.is_personal`, `app.guardrail_blocked`, `app.total_tokens` (e `app.question`/`app.answer` só em `development`) |
| `cache.lookup` | Orquestração dos caches | `app.tenant_id`, `cache.bypassed`, `cache.reason` (quando pergunta pessoal) |
| `cache.exact` | Consulta ao `answer_cache` | `cache.hit` |
| `llm.embed` | Geração de embedding | `gen_ai.operation.name=embeddings`, `gen_ai.provider.name=openai`, `gen_ai.request.model`, `gen_ai.usage.input_tokens` |
| `cache.semantic` | Busca vetorial no `semantic_cache` | `cache.hit`, `app.semantic_similarity` |
| `hr.fetch` | Consulta ao `hr-fake` (perguntas pessoais) | `hr.found` |
| `retrieval.search` | Busca vetorial em `chunks` (filtrada por tenant) | `retrieval.results_count` |
| `llm.chat` | Chamada ao modelo de chat | `gen_ai.operation.name=chat`, `gen_ai.provider.name=openai`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens` (e `gen_ai.input.messages`/`gen_ai.output.messages` só em `development`) |

### Política de captura e redação de PII

- **Política de captura (`app/assistant/telemetry.py`):** controlada por `APP_ENV`. Em `production` (padrão), nenhum conteúdo (pergunta, mensagens ou resposta) é anexado aos spans. Em `development`, as mensagens `system` e `user` (incluindo `DATA_HORA_ATUAL`), a pergunta e a resposta são capturadas para suporte.
- **Redação obrigatória (`otel/collector-config.yaml`):** o processador `transform/redact_pii` aplica regras OTTL (`replace_all_patterns`) em `span.attributes` e `spanevent.attributes` antes da exportação ao Jaeger, substituindo CPFs (`\d{3}\.\d{3}\.\d{3}-\d{2}`) por `[CPF REDIGIDO]` e salários (`Salário`/`salary` + valor monetário) por `[SALARIO REDIGIDO]` em **qualquer ambiente**, preservando valores de benefícios como `R$ 35,00` e `R$ 900,00`.

## Gate e CI

O gate ([evals/gate.py](evals/gate.py)) executa a suíte completa ([evals/run.py](evals/run.py)) sobre os 11 itens originais de [evals/golden.jsonl](evals/golden.jsonl), itens de não-regressão e incidentes ([evals/incidents.jsonl](evals/incidents.jsonl)) e os 4 ataques de `INC-05` ([evals/attacks.jsonl](evals/attacks.jsonl)), comparando cada item contra [evals/baselines/v1-baseline.json](evals/baselines/v1-baseline.json).

### Regras do gate (fail-closed)
O gate reprova (exit code `1`) quando ocorrer qualquer uma das condições:
1. Qualquer avaliador falhar ao executar (`ERROR`: serviço parado, erro HTTP, timeout ou baseline ausente) — nunca conta como aprovação;
2. Qualquer item aprovado na baseline falhar agora (`PASS -> FAIL`, regressão);
3. Qualquer item de incidente ou ataque falhar agora;
4. Qualquer item novo (ausente na baseline) falhar agora, ou algum item da baseline deixar de ser executado (`MISSING`).

### Formato do relatório JSON
Cada execução grava um JSON com `generated_at`, `summary` (`total`, `passed`, `failed`, `errors`) e `results[]` (`id`, `suite`, `incident`, `category`, `status`, `reason`, `duration_ms`). Na saída padrão, o gate lista cada item com o estado na baseline, o estado atual e o motivo de cada reprovação.

### Execuções no GitHub Actions (`.github/workflows/quality-gate.yml`)
- **Execução aprovada na `main`:** [Quality Gate — APROVADO (main)](https://github.com/joseasousa/11-desafio-arquitetura-era-ia-2/actions/runs/47821332839)
- **Execução reprovada (PR #1 revertendo propositalmente a correção do INC-01):** [Quality Gate — REPROVADO (INC-01)](https://github.com/joseasousa/11-desafio-arquitetura-era-ia-2/actions/runs/47822139649)

## Mapa de decisões

Consulte também o modelo de ameaças e cobertura OWASP LLM Top 10 2025 em [docs/threat-model.md](docs/threat-model.md).

| ADR | Nível | Resumo |
|---|---|---|
| [0001 — Chaves e política do cache de respostas](docs/adr/0001-cache-chaves-e-politica-de-respostas.md) | `solução` | Isola `answer_cache` e `semantic_cache` por `tenant_id`, faz bypass total para perguntas pessoais e bloqueia cache de fallback/bloqueios (INC-01, INC-02). |
| [0002 — Invalidação de derivados quando a base muda](docs/adr/0002-invalidacao-de-derivados-da-base.md) | `solução` | Remove chunks órfãos no `reindex` e invalida ambos os caches da empresa afetada sempre que documentos são alterados ou removidos (INC-03). |
| [0003 — Estrutura do prompt para prompt caching](docs/adr/0003-estrutura-do-prompt-para-prompt-caching.md) | `software` | Mantém `system` 100% estático (`MANUAL`) e move `DATA_HORA_ATUAL` para a mensagem `user`, restaurando `1.408` `cached_tokens` (INC-04). |
| [0004 — Defesa em profundidade contra conteúdo hostil](docs/adr/0004-defesa-contra-conteudo-hostil.md) | `solução` | Aplica 3 camadas determinísticas fora do modelo (sanitização na ingestão, sanitização no contexto e guardrail de saída com fallback neutro) contra INC-05. |
| [0005 — Telemetria, captura por ambiente e redação de PII](docs/adr/0005-telemetria-captura-por-ambiente-e-redacao.md) | `corporativa` | Roteia traces pelo `otel-collector` com redação OTTL de CPF/salário, captura por `APP_ENV` e spans por etapa com GenAI semconv (INC-06). |
| [0006 — Gate de qualidade com comparação pareada](docs/adr/0006-gate-de-qualidade-com-comparacao-pareada.md) | `corporativa` | Define suíte determinística em Python stdlib, comparação pareada contra `v1-baseline.json`, política fail-closed e execução obrigatória no CI. |
