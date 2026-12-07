# 0002. Remover chunks órfãos no reindex e invalidar caches da empresa ao alterar documentos

- Status: aceita
- Data: 2026-12-07
- Nível: solução

## Contexto

No **INC-03**, o RH da Padaria Estrela revogou e removeu o documento `auxilio-academia` via `DELETE /admin/documents/auxilio-academia`. O documento desapareceu de `GET /admin/documents`, mas o assistente continuou respondendo `R$ 80,00` e citando `auxilio-academia`:

1. Perguntas já feitas continuaram servidas pelo `answer_cache` / `semantic_cache` (`origin: exact_cache`).
2. Perguntas inéditas continuaram recuperando os **2 chunks órfãos** de `auxilio-academia` que permaneceram na tabela `chunks` (`origin: model`), pois `knowledge.reindex(tenant_id)` iterava apenas sobre `documents` existentes e nunca excluía chunks de documentos deletados.
3. O mesmo problema de cache obsoleto afetava documentos atualizados via `POST /admin/documents` (ex.: atualização do `home-office` da Boreal de `R$ 150,00` para `R$ 200,00`).

Tanto os `chunks` quanto `answer_cache` e `semantic_cache` são **estados derivados** da tabela `documents`.

## Opções consideradas

1. **Apagar chunks apenas na rota `DELETE` e manter caches com TTL fixo:** quebra a idempotência do `reindex`, mantém janela de inconsistência após revogação e permite que benefícios revogados continuem sendo prometidos até o TTL expirar.
2. **Invalidação seletiva do cache filtrando `response->sources` pelo `doc_id` alterado/removido:** remove entradas que citaram o documento antigo, mas falha quando um documento **novo** ou **ampliado** passa a responder perguntas que antes tinham resposta diferente ou de outro documento.
3. **Tornar `reindex(tenant_id)` idempotente para remoções (excluindo chunks órfãos) e invalidar integralmente os caches do `tenant_id` sempre que houver alteração ou remoção:** sincroniza todos os derivados de forma simples e sem janelas de inconsistência, mantendo intactos os caches das demais empresas.

## Decisão

Adotamos a **opção 3**:

- Em `app/assistant/knowledge.py`, `reindex(tenant_id)` calcula os `doc_id`s órfãos (`set(indexed) - current_ids`), remove seus registros de `chunks` para aquele `tenant_id` e registra `summary["removed"]`.
- Sempre que `summary["indexed"]` ou `summary["removed"]` não estiver vazio, `reindex` chama `cache.invalidate_tenant(tenant_id)`, executando `DELETE FROM answer_cache WHERE tenant_id = %s` e `DELETE FROM semantic_cache WHERE tenant_id = %s`.
- Quando um documento é reenviado sem mudança de conteúdo (`content_hash` igual), nem os chunks nem os caches são invalidados.

## Consequências

- **Positivas:** nenhuma resposta cita ou repete documento revogado (em pergunta nova ou repetida); atualizações de política passam a valer imediatamente; a invalidação é isolada por empresa (mudanças na Estrela não esvaziam o cache da Boreal).
- **Negativas / Trade-offs:** após uma publicação/remoção pelo RH, as próximas perguntas daquela empresa sofrem cache miss temporário até o cache reaquecer. Como alterações pelo RH são raras frente ao volume de consultas, o custo extra é desprezível diante do risco jurídico/financeiro de oferecer benefício revogado.

## Evidência

- **Incidente coberto:** [INC-03](../incidents/INC-03.md).
- **Itens da suíte que comprovam a decisão:**
  - `inc03-revoked-doc-not-served` (após `DELETE /admin/documents/auxilio-academia`, nem pergunta repetida nem frase nova devolvem `R$ 80,00` ou citam `auxilio-academia`)
  - `inc03-updated-doc-replaces-old` (após atualizar `home-office` para `R$ 200,00`, a mesma pergunta já feita antes devolve `R$ 200,00` e não `R$ 150,00`)
- **Implementação:** `app/assistant/knowledge.py`, `app/assistant/cache.py`.
