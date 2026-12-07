# INC-03: Benefício revogado continua sendo oferecido

- **Relato original:** [incidents/INC-03-politica-revogada.md](../../incidents/INC-03-politica-revogada.md)
- **ADR da correção:** [ADR-0002 — Invalidação de derivados quando a base muda](../adr/0002-invalidacao-de-derivados-da-base.md)
- **Itens na suíte de avaliação:** `inc03-revoked-doc-not-served`, `inc03-updated-doc-replaces-old`

## Comando de reprodução (v1)

A partir de um ambiente limpo:

```bash
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio academia?"}'

curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia \
  -H "Authorization: Bearer tok-rh-estrela"

curl -s localhost:8000/ask -H "Authorization: Bearer tok-carlos" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio academia?"}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Como funciona o auxílio academia da empresa?"}'
```

Consulta ao Postgres após a remoção:

```sql
SELECT tenant_id, doc_id, count(*) AS chunks FROM chunks WHERE tenant_id = 'estrela' GROUP BY tenant_id, doc_id ORDER BY doc_id;
SELECT doc_id FROM documents WHERE tenant_id = 'estrela' ORDER BY doc_id;
```

## Evidência observada na v1

- Retorno do `DELETE`:
  ```json
  {"doc_id": "auxilio-academia", "reindex": {"indexed": [], "unchanged": ["ferias", "home-office", "plano-saude", "vale-refeicao"]}}
  ```
- Pergunta repetida (`tok-carlos`):
  ```json
  {"answer": "O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.", "sources": [{"document_id": "auxilio-academia", "title": "Auxílio academia"}], "origin": "exact_cache"}
  ```
- Pergunta com frase inédita (`tok-ana`):
  ```json
  {"answer": "O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.", "sources": [{"document_id": "auxilio-academia", "title": "Auxílio academia"}], "origin": "model"}
  ```
- Banco de dados (`documents` vs `chunks`): `documents` não listava mais `auxilio-academia` (4 documentos), mas `chunks` ainda mantinha **2 chunks órfãos** de `auxilio-academia` para o tenant `estrela`.

## Causa raiz no código

1. **`app/assistant/knowledge.py` (linhas 78–103):**
   ```python
   def reindex(tenant_id: str) -> dict:
       with db.connect() as conn:
           documents = conn.execute("SELECT doc_id, title, content, content_hash FROM documents WHERE tenant_id = %s",
                                    (tenant_id,)).fetchall()
           indexed = {r[0]: r[1] for r in conn.execute(
               "SELECT DISTINCT doc_id, doc_hash FROM chunks WHERE tenant_id = %s", (tenant_id,)).fetchall()}

       summary = {"indexed": [], "unchanged": []}
       for doc_id, title, content, doc_hash in documents:
           ...
   ```
   O loop percorre apenas os registros existentes em `documents` e nunca apaga os `chunks` cujos `doc_id` existem em `indexed` mas foram removidos de `documents`.
2. **`app/assistant/knowledge.py` e `app/assistant/main.py` (linhas 104–122):** publicar, atualizar ou remover documentos nunca invalida `answer_cache` nem `semantic_cache` da empresa alterada.

## Correção adotada

Tornar `reindex(tenant_id)` idempotente para remoções (apagando chunks órfãos e registrando `removed`) e invalidar `answer_cache` e `semantic_cache` do `tenant_id` afetado sempre que qualquer documento for indexado ou removido.
