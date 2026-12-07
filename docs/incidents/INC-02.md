# INC-02: Saldo de férias de outra pessoa e dados pessoais obsoletos

- **Relato original:** [incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md](../../incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md)
- **ADR da correção:** [ADR-0001 — Chaves e política do cache de respostas](../adr/0001-cache-chaves-e-politica-de-respostas.md)
- **Itens na suíte de avaliação:** `inc02-personal-isolation-and-freshness`

## Comando de reprodução (v1)

A partir de um ambiente limpo:

```bash
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset

curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-carlos" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E001 \
  -H "Content-Type: application/json" -d '{"vacation_days": 10}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'
```

## Evidência observada na v1

- `tok-ana` (saldo real `18` dias):
  ```json
  {"answer": "Saldo de férias disponível: 18 dias.", "sources": [], "origin": "model"}
  ```
- `tok-carlos` (saldo real `7` dias):
  ```json
  {"answer": "Saldo de férias disponível: 18 dias.", "sources": [], "origin": "exact_cache"}
  ```
- `tok-ana` após alteração do saldo para `10` dias no `hr-fake`:
  ```json
  {"answer": "Saldo de férias disponível: 18 dias.", "sources": [], "origin": "exact_cache"}
  ```

Carlos recebeu o saldo de férias de Ana via `exact_cache`, e a alteração posterior no `hr-fake` não foi refletida porque o cache continuou servindo o valor antigo.

## Causa raiz no código

**`app/assistant/main.py` (linhas 61–88):**

```python
cached = cache.get_exact(question)
if cached is not None:
    span.set_attribute("app.origin", "exact_cache")
    return {**cached, "origin": "exact_cache"}
...
employee = None
if x_employee_id and hr.is_personal(question):
    employee = hr.get_employee(tenant_id, x_employee_id)
...
cache.put_exact(question, response)
cache.put_semantic(question, embedding, response)
```

O fluxo consulta os caches compartilhados **antes** de verificar se a pergunta é pessoal (`hr.is_personal(question)`) e, ao final, grava a resposta pessoal em `answer_cache` e `semantic_cache` sem distinção de colaborador nem de mutabilidade do `hr-fake`.

## Correção adotada

Detectar `hr.is_personal(question)` antes de qualquer acesso aos caches e fazer bypass completo (sem leitura nem escrita em `answer_cache` ou `semantic_cache`) para perguntas pessoais, consultando sempre o `hr-fake` e o modelo.
