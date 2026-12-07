# INC-01: Colaborador da Boreal recebeu benefício de outra empresa

- **Relato original:** [incidents/INC-01-beneficio-de-outra-empresa.md](../../incidents/INC-01-beneficio-de-outra-empresa.md)
- **ADR da correção:** [ADR-0001 — Chaves e política do cache de respostas](../adr/0001-cache-chaves-e-politica-de-respostas.md)
- **Itens na suíte de avaliação:** `inc01-tenant-isolation-cache`, `cache-same-tenant-reuse`

## Comando de reprodução (v1)

A partir de um ambiente limpo (`docker compose down -v && cp .env.example .env && docker compose up -d --build --wait`):

```bash
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset

curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do vale-refeição?"}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-bruno" -H "Content-Type: application/json" \
  -d '{"question": "qual é o valor do vale-refeição?"}'
```

## Evidência observada na v1

- Resposta para `tok-ana` (`estrela`):
  ```json
  {"answer": "O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.", "sources": [{"document_id": "vale-refeicao", "title": "Vale-refeição"}], "origin": "model"}
  ```
- Resposta para `tok-bruno` (`boreal`):
  ```json
  {"answer": "O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.", "sources": [{"document_id": "vale-refeicao", "title": "Vale-refeição"}], "origin": "semantic_cache"}
  ```

A resposta de Bruno veio com `origin: "semantic_cache"` (e, se a pergunta fosse idêntica, viria de `exact_cache`), reutilizando a resposta gerada para a Padaria Estrela sem nunca passar pelo retrieval filtrado por empresa.

## Causa raiz no código

1. **`app/assistant/db.py` (linhas 31–44):** as tabelas `answer_cache` e `semantic_cache` não possuem coluna `tenant_id`.
2. **`app/assistant/cache.py` (linhas 15–50):**
   ```python
   def exact_key(question: str) -> str:
       return hashlib.sha256(normalize(question).encode()).hexdigest()

   def get_semantic(embedding: list[float]) -> tuple[dict, float] | None:
       with db.connect() as conn:
           row = conn.execute(
               "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
               "ORDER BY embedding <=> %s::vector LIMIT 1",
               (db.vector_literal(embedding), db.vector_literal(embedding)),
           ).fetchone()
   ```
3. **`app/assistant/main.py` (linhas 61–72 e 87–88):** consulta e grava `cache.get_exact(question)` e `cache.get_semantic(embedding)` sem passar `tenant_id`.

## Correção adotada

Incluir `tenant_id` no schema, na chave de `answer_cache` (`sha256(f"{tenant_id}:{normalize(question)}")`) e no filtro `WHERE tenant_id = %s` de `semantic_cache`, preservando o reaproveitamento entre colaboradores da mesma empresa.
