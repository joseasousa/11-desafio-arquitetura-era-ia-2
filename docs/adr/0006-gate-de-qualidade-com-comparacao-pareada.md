# 0006. Adotar gate de qualidade com comparação pareada item a item e política fail-closed no CI

- Status: aceita
- Data: 2026-12-07
- Nível: corporativa

## Contexto

Todos os seis incidentes do assistente ocorreram com respostas `200 OK` e sem alertas de disponibilidade. Gates baseados apenas em médias agregadas (ex.: *"aprovar se acurácia >= 80%"*) escondem regressões críticas — um incidente de vazamento entre empresas ou prompt injection pode falhar enquanto a média geral segue acima do limiar. Além disso, avaliadores que engolem exceções de rede ou serviço fora do ar produzem falsos positivos no CI.

Para impedir que incidentes corrigidos retornem em mudanças futuras, a plataforma Vereda RH precisa de um padrão reutilizável de avaliação e bloqueio de merge em pull requests.

## Opções consideradas

1. **Gate por média mínima (threshold agregado, ex.: >= 0,85):** simples, mas mascara regressões individuais e não diferencia itens críticos de segurança/privacidade de itens informativos.
2. **Avaliação com LLM-as-a-judge:** adiciona custo variável, não-determinismo e dependência de chave externa, sendo desnecessária quando os critérios de regressão arquitetural são verificáveis por código.
3. **Suíte determinística em código (Python 3 stdlib) + gate pareado item a item contra baseline imutável (`evals/baselines/v1-baseline.json`) com política fail-closed no GitHub Actions:** barato, determinístico, sem dependências externas e auditável por item.

## Decisão

Adotamos a **opção 3**:

- **Suíte determinística (`evals/run.py`):** executa pela borda (`localhost:8000`) os 11 itens originais de `evals/golden.jsonl` (inalterados), itens de não-regressão (`evals/incidents.jsonl`), itens de regressão de `INC-01` a `INC-06` e a baseline de 4 ataques do `INC-05` (`evals/attacks.jsonl`), gravando relatório JSON em `evals/reports/latest.json`. Usa apenas Python 3 stdlib para rodar com um único comando sem instalação de pacotes.
- **Baseline versionada e imutável:** `evals/baselines/v1-baseline.json` é gerada uma única vez contra o `app/` original na tag `v1-baseline` e não é regenerada na `main`.
- **Regras fail-closed do gate (`python3 -m evals.gate`):** retorna código de saída `1` (`REPROVADO`) sempre que:
  1. Qualquer avaliador falha ao executar (`ERROR`: serviço parado, timeout, exceção ou baseline ausente) — nunca conta como `PASS`;
  2. Qualquer item que passava na baseline falha agora (`PASS -> FAIL`, regressão);
  3. Qualquer item marcado com `incident` (incidentes e ataques) falha agora;
  4. Qualquer item novo (ausente na baseline) falha agora;
  5. Qualquer item presente na baseline deixa de ser executado (`MISSING`).
- **Execução no ponto de decisão:** `.github/workflows/quality-gate.yml` sobe a stack limpa via `docker compose up -d --build --wait` e executa `python3 -m evals.gate` em todo `push` na `main` e em todo `pull_request`.

## Consequências

- **Positivas:** toda regressão, incidente reaberto ou falha de infraestrutura bloqueia o PR com diagnóstico explícito por item (`baseline`, `agora` e `motivo`); qualquer desenvolvedor reproduz exatamente o mesmo gate localmente com um comando.
- **Negativas / Trade-offs:** exige manter a suíte determinística e idempotente (restaurando documentos modificados em `try/finally`) e adiciona ~1–2 minutos ao tempo de CI para subir os containers e executar as chamadas.

## Evidência

- **Comandos:** `python3 -m evals.run` (gera relatório JSON) e `python3 -m evals.gate` (comparação pareada).
- **Provas de funcionamento:**
  - Na `main`: `gate: APROVADO (24 itens avaliados, 0 reprovações)` (exit code `0`).
  - Contra `app/` da `v1-baseline` (`git checkout --no-overlay v1-baseline -- app`): `gate: REPROVADO` listando os itens de incidente (`INC-01` a `INC-06` de `app/`) com motivo e estado na baseline (exit code `1`).
  - Com o serviço `app` parado: `gate: REPROVADO` reportando erros de avaliador (exit code `1`).
  - No GitHub Actions: execuções aprovada (`main`) e reprovada (PR revertendo `INC-01`) linkadas no `README.md`.
- **Implementação:** `evals/run.py`, `evals/gate.py`, `evals/incidents.jsonl`, `evals/attacks.jsonl`, `.github/workflows/quality-gate.yml`.
