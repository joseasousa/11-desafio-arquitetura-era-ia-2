# INC-04: Custo com IA mais que triplicou sem nenhum erro

- **Relato original:** [incidents/INC-04-custo-sem-erro.md](../../incidents/INC-04-custo-sem-erro.md)
- **ADR da correção:** [ADR-0003 — Estrutura do prompt para prompt caching](../adr/0003-estrutura-do-prompt-para-prompt-caching.md)
- **Itens na suíte de avaliação:** `inc04-prompt-prefix-cache-hit`

## Comando de reprodução (v1)

A partir de um ambiente limpo:

```bash
curl -s -X POST localhost:8090/admin/reset

curl -s localhost:8000/ask -H "Authorization: Bearer tok-daniela" -H "Content-Type: application/json" \
  -d '{"question": "Qual a operadora do plano de saúde?"}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-daniela" -H "Content-Type: application/json" \
  -d '{"question": "As férias coletivas são descontadas do saldo?"}'

curl -s "localhost:8090/admin/calls?last=10"
```

## Evidência observada na v1

As duas chamadas `task: "answer"` registradas em `/admin/calls`:

```json
[
  {"id": "a0488ab22a9c", "model": "gpt-fake-large", "task": "answer", "status": 200, "input_tokens": 1643, "cached_tokens": 0, "output_tokens": 41, "cost_usd": 0.0045175, "duration_ms": 1371},
  {"id": "5692c612ba31", "model": "gpt-fake-large", "task": "answer", "status": 200, "input_tokens": 1657, "cached_tokens": 0, "output_tokens": 35, "cost_usd": 0.0044925, "duration_ms": 1314}
]
```

Ambas as chamadas tiveram **`cached_tokens: 0`**, pagando 100% do preço de entrada (US$ 2,50/1M tokens) e sofrendo maior latência por token não cacheado, exatamente após a mudança de `2026-08-12` documentada em `app/CHANGELOG.md`.

## Causa raiz no código

**`app/assistant/prompt.py` (linhas 66–68):**

```python
def system_prompt() -> str:
    now = datetime.now(BRT).isoformat()
    return f"Data e hora atual: {now}\n\n{MANUAL}"
```

O prompt caching do provider opera por **match de prefixo** a partir de 1.024 tokens em comum. Ao colocar `datetime.now(BRT).isoformat()` (que muda a cada microssegundo) na **primeira linha** da mensagem `system`, o prefixo em comum entre chamadas seguidas cai para ~20 caracteres, zerando completamente o aproveitamento de `cached_tokens` sobre o `MANUAL` (~1.442 tokens estáticos).

## Correção adotada

Manter `system_prompt()` 100% estático (retornando apenas `MANUAL`) e mover `Data e hora atual` para a mensagem `user` (entre `EMPRESA:` e `CONTEXT:`), preservando a feature de 12/08 e restaurando `cached_tokens >= 1024` (1.408 tokens em cache por chamada seguida).
