# 0003. Manter system prompt estático e mover data/hora atual para a mensagem user

- Status: aceita
- Data: 2026-12-07
- Nível: software

## Contexto

No **INC-04**, o custo médio diário com o provider de IA saltou de US$ 1,59 (01/08–11/08) para US$ 5,43 (12/08–31/08) com o mesmo volume de chamadas (~1.200/dia), sem erros HTTP. O `app/CHANGELOG.md` registra em `2026-08-12` a inclusão da data e hora atuais no início das instruções do modelo (`system_prompt()`).

O prompt caching do provider (tanto no `provider-fake` quanto em providers reais) funciona por **match de prefixo** a partir de 1.024 tokens em comum, cobrando tokens em cache a 10% do preço de entrada (US$ 0,25/1M vs. US$ 2,50/1M) e reduzindo a latência proporcionalmente aos tokens não cacheados.

Medição real no código:
- O texto estático `MANUAL` em `app/assistant/prompt.py` possui **5.759 caracteres** (`<|system|>\n{MANUAL}\n` = 5.771 chars = **1.442 tokens**, arredondado em blocos de 128 para **1.408 `cached_tokens`**).
- Ao prefixar `Data e hora atual: {datetime.now(BRT).isoformat()}\n\n` no início do `system` prompt, o prefixo em comum caía para ~20 caracteres em cada chamada, zerando `cached_tokens` (`0`) e elevando o custo por chamada de `~US$ 0,0014` para `~US$ 0,0045` (aumento de ~3,2x).

A feature de `2026-08-12` é requisito obrigatório: o modelo deve continuar recebendo a data e a hora atuais em toda chamada.

## Opções consideradas

1. **Remover a data e a hora das mensagens:** restaura o cache, mas quebra a feature de produto de 12/08 (violação de requisito).
2. **Mover a data e a hora para o final do `system` prompt (após `MANUAL`):** restaura os 1.408 tokens cacheados, mas mantém conteúdo dinâmico dentro da mensagem `system`; qualquer futura instrução estática adicionada depois da data quebraria o cache novamente.
3. **Manter `system_prompt()` 100% estático (`MANUAL`) e enviar `DATA_HORA_ATUAL: <iso>` na mensagem `user` (entre `EMPRESA:` e `CONTEXT:`):** separa estritamente instruções imutáveis (prefixo cacheável) de metadados dinâmicos por requisição, sendo compatível com o parser de `TASK: answer` do `provider-fake` e visível no trace em `development`.

## Decisão

Adotamos a **opção 3** em `app/assistant/prompt.py`: `system_prompt()` retorna exclusivamente `MANUAL`, e `build_messages()` injeta `DATA_HORA_ATUAL: {now}` na mensagem `user` logo após `EMPRESA:` e antes de `CONTEXT:`.

## Consequências

- **Positivas:** todas as chamadas seguidas ao `gpt-fake-large` dentro da janela de 5 minutos reaproveitam **1.408 tokens** de prefixo (`cached_tokens >= 1024`), reduzindo o custo por chamada de `US$ 0,0045` para `US$ 0,0014` (~69% de redução) e reduzindo a latência em ~560 ms por requisição; a data e hora continuam presentes em toda chamada ao modelo.
- **Negativas / Trade-offs:** qualquer alteração no texto do `MANUAL` continua invalidando o cache de prefixo por até 5 minutos (comportamento esperado em deploys).

## Evidência

- **Incidente coberto:** [INC-04](../incidents/INC-04.md).
- **Item da suíte que comprova a decisão:** `inc04-prompt-prefix-cache-hit` (duas perguntas seguidas ao modelo geram `cached_tokens = 1408 >= 1024` em `GET /admin/calls`).
- **Verificação da feature de 12/08:** em `APP_ENV=development`, o atributo `gen_ai.input.messages` do span `llm.chat` no Jaeger exibe a linha `DATA_HORA_ATUAL: <timestamp ISO-8601 BRT>` na mensagem `user`.
- **Implementação:** `app/assistant/prompt.py`.
