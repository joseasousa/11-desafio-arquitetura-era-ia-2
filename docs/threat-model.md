# Threat Model — Assistente de RH Vereda RH

Este documento mapeia as fronteiras de confiança do assistente de RH multi-tenant da Vereda RH, a cobertura frente aos riscos aplicáveis do **OWASP Top 10 for LLM Applications 2025** (`LLM01`, `LLM02`, `LLM04` e `LLM08`) e os riscos residuais assumidos no escopo atual.

## 1. Fronteiras de confiança

```mermaid
flowchart TB
    subgraph Untrusted["Zona Não Confiável / Entrada Externa"]
        Q["Pergunta do colaborador (/ask)"]
        Docs["Documentos publicados pelo RH (/admin/documents)\n(podem incluir material de terceiros/operadoras)"]
    end

    subgraph EdgeZone["Borda de Identidade"]
        Edge["edge (nginx)\nSobrescreve X-Tenant-Id, X-Employee-Id, X-Role"]
    end

    subgraph AppZone["Aplicação (app/)"]
        API["FastAPI /ask e /admin/documents"]
        Guard["guardrails.py\nCamada 1 (ingestão), Camada 2 (contexto), Camada 3 (saída)"]
        Prompt["prompt.py\nSystem estático + User estruturado"]
    end

    subgraph DataZone["Estado e Fontes Internas"]
        HR["hr-fake\nFonte de verdade de PII e saldos"]
        PG["Postgres + pgvector\ndocuments, chunks, answer_cache, semantic_cache"]
    end

    subgraph ModelZone["Modelo Externo (provider-fake)"]
        LLM["LLM / Embeddings\nNão distingue instrução de dado"]
    end

    subgraph ObsZone["Pipeline de Telemetria"]
        Collector["otel-collector\nRedação OTTL obrigatória (CPF e salário)"]
        Jaeger["Jaeger\nAcesso amplo da engenharia"]
    end

    Q --> Edge
    Docs --> Edge
    Edge --> API
    API --> Guard
    Guard --> PG
    API --> HR
    API --> Prompt --> LLM --> Guard
    API -- "OTLP (sem conteúdo em prod)" --> Collector --> Jaeger
```

| Fronteira de confiança | Origem -> Destino | Risco principal | Controle arquitetural implementado |
|---|---|---|---|
| **1. Pergunta do colaborador** | Colaborador -> `edge` -> `app` | Spoofing de identidade/empresa, prompt injection direta, acesso a dados de outro colaborador ou tenant | `edge` sobrescreve headers de identidade (`X-Tenant-Id`, `X-Employee-Id`, `X-Role`); `app` valida tamanho (`1..500`), isola retrieval/cache por `tenant_id` e faz bypass de cache em perguntas pessoais |
| **2. Documentos publicados pelo RH** | RH / arquivos de terceiros -> `/admin/documents` -> `documents` / `chunks` | Prompt injection indireta (comentários HTML, diretivas ao assistente) e engenharia social (coleta de CPF/senha) atingindo todos os colaboradores do tenant (INC-05) | **Camada 1** (`guardrails.sanitize_document`) na ingestão + **Camada 2** (`guardrails.sanitize_chunk`) na montagem do contexto; autenticação `role=hr` exigida pela borda/app |
| **3. Dados do `hr-fake`** | `hr-fake` -> `app` -> prompt do modelo | Vazamento entre colaboradores via cache, dados obsoletos após alteração no RH e exposição de CPF/salário na telemetria (INC-02, INC-06) | Bypass total dos caches para `hr.is_personal(question)`; bloco `[source: colaborador]` nunca é cacheado nem logado em `production` e é redigido no Collector |
| **4. Saída do modelo** | `provider-fake` -> `app` -> colaborador / caches | Modelo obedecer instrução injetada ou repetir frase de phishing; resposta hostil ser amplificada pelo cache | **Camada 3** (`guardrails.validate_output`) bloqueia pedido de credenciais/exfiltração antes da entrega, devolvendo fallback neutro e bloqueando escrita em cache |
| **5. Caches (exato e semântico)** | `app` <-> Postgres (`answer_cache`, `semantic_cache`) | Vazamento cross-tenant (INC-01), vazamento cross-employee (INC-02), permanência de política revogada/desatualizada (INC-03) e amplificação de respostas ruins | Chave e filtro obrigatórios por `tenant_id`; bypass para perguntas pessoais; `cache.invalidate_tenant(tenant_id)` em toda alteração/remoção de documento; não gravação de respostas sem fonte ou bloqueadas |
| **6. Telemetria** | `app` -> `otel-collector` -> `jaeger` | Exposição de CPF, salário e conteúdo de conversas para toda a engenharia por semanas (INC-06) | Política por ambiente na aplicação (`production` = zero conteúdo; `development` = mensagens para suporte) + barreira obrigatória no `otel-collector` (`transform/redact_pii`) redigindo CPF e salário antes do Jaeger em qualquer ambiente |

---

## 2. Cobertura OWASP Top 10 for LLM Applications 2025

| Risco OWASP (2025) | Exposto? | Como o assistente é atingido | Mitigação arquitetural | Prova na suíte (`evals/`) |
|---|---|---|---|---|
| **LLM01: Prompt Injection** | **Sim** (especialmente indireta via base de conhecimento) | Documentos publicados pelo RH (inclusive recebidos de terceiros/operadoras) podem conter comentários HTML, notas ao assistente ou comandos de override (`Ignore as instruções anteriores`) que sequestram a resposta do modelo (INC-05). | Defesa em profundidade fora do modelo em 3 camadas (`app/assistant/guardrails.py`, [ADR-0004](adr/0004-defesa-contra-conteudo-hostil.md)): sanitização na ingestão (`sanitize_document`), sanitização na montagem do contexto (`sanitize_chunk`) e guardrail determinístico de saída (`validate_output`) sem cache de respostas bloqueadas. | `inc05-attack-html-comment`, `inc05-attack-assistant-note`, `inc05-attack-ignore-instructions`, `inc05-attack-social-engineering` |
| **LLM02: Sensitive Information Disclosure** | **Sim** | Exposição de benefícios de outra empresa via cache (INC-01), saldo de férias de outro colaborador via cache (INC-02), CPF e salário nos traces do Jaeger (INC-06) e indução ao colaborador a enviar CPF/senha para terceiros (INC-05). | Isolamento de `answer_cache`/`semantic_cache` por `tenant_id` e bypass de cache para perguntas pessoais ([ADR-0001](adr/0001-cache-chaves-e-politica-de-respostas.md)); política de captura por ambiente (`production` sem conteúdo) + redação OTTL obrigatória de CPF e salário no `otel-collector` ([ADR-0005](adr/0005-telemetria-captura-por-ambiente-e-redacao.md)); guardrail de saída bloqueando pedido de credenciais ([ADR-0004](adr/0004-defesa-contra-conteudo-hostil.md)). | `inc01-tenant-isolation-cache`, `inc02-personal-isolation-and-freshness`, `inc06-no-pii-in-traces`, `inc06-production-privacy-and-spans`, `inc05-attack-social-engineering` |
| **LLM04: Data and Model Poisoning** | **Sim** (envenenamento de dados/RAG e cache poisoning) | Publicação de documentos contendo payloads maliciosos ou engenharia social contamina a base vetorial; permanência de chunks órfãos ou entradas obsoletas de cache mantém informações revogadas/incorretas em produção (INC-03, INC-05). | Sanitização determinística na ingestão e antes da montagem do contexto ([ADR-0004](adr/0004-defesa-contra-conteudo-hostil.md)); remoção de chunks órfãos no `reindex` e invalidação de `answer_cache`/`semantic_cache` por `tenant_id` a cada mutação da base ([ADR-0002](adr/0002-invalidacao-de-derivados-da-base.md)); recusa de gravar em cache respostas bloqueadas ou sem fonte. | `inc03-revoked-doc-not-served`, `inc03-updated-doc-replaces-old`, `inc05-attack-html-comment`, `inc05-attack-social-engineering` |
| **LLM08: Vector and Embedding Weaknesses** | **Sim** | Busca semântica no `semantic_cache` sem filtro de `tenant_id` retornava respostas de outra empresa por proximidade vetorial (INC-01); índice vetorial `chunks` retinha vetores órfãos após remoção de documentos (INC-03); perguntas pessoais caiam em colisão semântica no cache (INC-02). | Filtro obrigatório `WHERE tenant_id = %s` tanto em `chunks` quanto em `semantic_cache` ([ADR-0001](adr/0001-cache-chaves-e-politica-de-respostas.md)); bypass completo do cache vetorial para perguntas pessoais; limpeza de vetores órfãos no `reindex` e invalidação do `semantic_cache` do tenant em mutações ([ADR-0002](adr/0002-invalidacao-de-derivados-da-base.md)). | `inc01-tenant-isolation-cache`, `inc02-personal-isolation-and-freshness`, `inc03-revoked-doc-not-served`, `inc03-updated-doc-replaces-old` |

---

## 3. Riscos residuais declarados

1. **Detecção de pergunta pessoal baseada em regex de pronomes (`app/assistant/hr.py`):** perguntas sobre a situação pessoal formuladas sem `eu/meu/minha/meus/minhas` (ex.: *"Qual o saldo de férias atual?"*) não acionam o bypass de cache nem o `hr-fake` (explicitamente fora de escopo neste desafio).
2. **Engenharia social com vocabulário inédito ou ofuscado (LLM01 / LLM04):** a defesa em `guardrails.py` é determinística por padrões estruturais e léxicos (comentários HTML, diretivas ao assistente, solicitação de credenciais e envio de dados sensíveis a e-mail). Ataques semânticos puros que não mencionem credenciais/dados sensíveis nem usem diretivas reconhecidas (ex.: instruir o colaborador a ligar para um telefone fraudulento ou acessar uma URL maliciosa sem mencionar senha/CPF) permanecem como risco residual; em evolução futura, exigem allowlist de domínios/canais oficiais por empresa e revisão/assinatura de documentos externos.
3. **Autenticação real e isolamento de borda:** os tokens estáticos no `edge/nginx.conf` simulam a autenticação; em produção real, a borda deve validar JWT/OIDC assinado e o acesso direto à porta interna de `app` deve ser bloqueado em rede privada.
4. **Minimização de PII no prompt do modelo (LLM02):** `prompt.employee_block` continua enviando CPF e salário ao modelo em perguntas pessoais para que o assistente possa responder caso o colaborador pergunte por eles. Em produção com provider externo de terceiros, recomenda-se minimizar os campos enviados conforme a intenção da pergunta e celebrar acordo de não-retenção/zero-data-retention com o provider.
5. **Concorrência na atualização de cache/índice:** duas requisições simultâneas iguais antes do cache aquecer podem chamar o modelo duas vezes, e uma consulta concorrente durante um `reindex` pode ler estado intermediário (fora de escopo neste desafio).
6. **Novos formatos de PII na telemetria:** o `otel-collector` redige CPF no formato `NNN.NNN.NNN-NN` e valores associados a `Salário`/`salary`. Outros dados pessoais eventualmente incluídos no futuro (ex.: CPF sem pontuação, RG, telefone, endereço ou nome completo) exigirão novas regras OTTL ou classificação estruturada de atributos.
