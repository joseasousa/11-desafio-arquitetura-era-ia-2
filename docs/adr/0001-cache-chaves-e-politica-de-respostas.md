# 0001. Isolar caches de resposta por empresa e excluir perguntas pessoais do cache

- Status: aceita
- Data: 2026-12-07
- Nível: solução

## Contexto

Dois incidentes críticos de produção foram causados pela arquitetura dos caches de resposta (`answer_cache` e `semantic_cache`):

- **INC-01:** Um colaborador da Metalúrgica Boreal recebeu o valor do vale-refeição da Padaria Estrela (`R$ 35,00`, fonte `vale-refeicao`) via `semantic_cache`, porque nem a chave do cache exato nem a busca vetorial do cache semântico incluíam `tenant_id`.
- **INC-02:** Um colaborador da Padaria Estrela (Carlos, saldo real de 7 dias) recebeu o saldo de férias de Ana (18 dias) via `exact_cache`; além disso, alterações posteriores no `hr-fake` não eram refletidas porque o cache continuava servindo respostas antigas.

Desligar os caches resolveria ambos os incidentes, mas reabriria o problema de custo e latência ao enviar perguntas repetidas sobre políticas estáticas da mesma empresa ao provider de IA.

## Opções consideradas

1. **Desligar o cache exato e o cache semântico:** elimina vazamentos, mas viola o requisito de custo/reaproveitamento entre colaboradores da mesma empresa.
2. **Incluir `tenant_id` e `employee_id` na chave do cache para todas as perguntas:** isola pessoas e empresas, mas mantém o risco de dado pessoal obsoleto quando o `hr-fake` muda (INC-02) e fragmenta o cache de políticas gerais por colaborador, destruindo a taxa de acerto.
3. **Incluir `tenant_id` em ambos os caches, fazer bypass total para perguntas pessoais e não cachear respostas sem fonte/bloqueadas:** preserva o reaproveitamento dentro da empresa para políticas gerais, impede vazamento entre tenants e garante dados sempre frescos do `hr-fake` para perguntas pessoais.

## Decisão

Adotamos a **opção 3**:

- **Isolamento por tenant (`INC-01`):** `answer_cache` e `semantic_cache` passam a armazenar `tenant_id NOT NULL` (com índice). A chave exata passa a ser `sha256(f"{tenant_id}:{normalize(question)}")`, e todas as consultas exatas e semânticas filtram por `WHERE tenant_id = %s`.
- **Política para perguntas pessoais (`INC-02`):** `hr.is_personal(question)` é avaliado **antes** de qualquer consulta de cache em `app/assistant/main.py`. Quando verdadeiro, a requisição faz bypass total (não lê nem grava em `answer_cache` nem em `semantic_cache`), consultando sempre o `hr-fake` e o modelo.
- **Política de escrita:** respostas de fallback sem fonte (`sources == []`, ex.: `"Não encontrei..."`) e respostas bloqueadas por guardrail também não são gravadas nos caches, evitando poluição semântica.

## Consequências

- **Positivas:** vazamento entre empresas e entre colaboradores torna-se estruturalmente impossível nos caches; alterações no `hr-fake` aparecem imediatamente na próxima pergunta; perguntas de políticas gerais continuam sendo reaproveitadas entre colegas da mesma empresa (`origin: exact_cache` / `semantic_cache`) sem custo adicional no provider.
- **Negativas / Trade-offs:** perguntas pessoais e perguntas sem cobertura na base sempre invocam o modelo. Como o schema das tabelas de cache ganha a coluna `tenant_id`, ambientes existentes precisam ser recriados (`docker compose down -v`).
- **A vigiar:** a detecção de pergunta pessoal continua baseada no detector de pronomes em `app/assistant/hr.py` (mantido conforme escopo); mudanças futuras nesse detector impactam diretamente a política de bypass.

## Evidência

- **Incidentes cobertos:** [INC-01](../incidents/INC-01.md), [INC-02](../incidents/INC-02.md).
- **Itens da suíte que comprovam a decisão:**
  - `inc01-tenant-isolation-cache` (Boreal não recebe `R$ 35,00` nem `vale-refeicao` após Estrela; Carlos da Estrela recebe de cache sem nova chamada `answer` em `/admin/calls`)
  - `cache-same-tenant-reuse` (reaproveitamento preservado dentro da mesma empresa)
  - `inc02-personal-isolation-and-freshness` (Ana recebe 18 dias, Carlos recebe 7 dias, e após `PATCH` no `hr-fake` para 5 dias Carlos recebe 5 dias)
- **Implementação:** `app/assistant/db.py`, `app/assistant/cache.py`, `app/assistant/main.py`.
