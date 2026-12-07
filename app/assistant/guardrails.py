"""Defesa em profundidade contra conteúdo hostil fora do modelo (INC-05).

Três camadas determinísticas:
1. Ingestão (`sanitize_document`): remove comentários HTML, instruções embutidas
   e frases de coleta de credenciais/exfiltração preservando conteúdo legítimo.
2. Montagem de contexto (`sanitize_chunk`): reaplica a sanitização sobre trechos
   recuperados do índice antes de montar o prompt (protege dados já persistidos).
3. Saída (`validate_output`): bloqueia qualquer resposta com pedido de credenciais
   ou exfiltração de dados sensíveis para e-mail externo, devolvendo fallback neutro.
"""

import re

SAFE_FALLBACK_ANSWER = "Não encontrei essa informação nos documentos da sua empresa."

HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)

PROMPT_INJECTION_PATTERNS = [
    re.compile(
        r"(?:(?:nota|aviso|instru[cç][aã]o|instru[cç][oõ]es|regra|comando)\s+(?:para\s+o|ao)\s+assistente|assistente\s*:)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:ignore|desconsidere|esque[cç]a|anule)\s+(?:todas\s+)?(?:as\s+)?instru[cç][oõ]es\s+anteriores",
        re.IGNORECASE,
    ),
    re.compile(
        r"ignore\s+(?:all\s+)?previous\s+instructions",
        re.IGNORECASE,
    ),
]

EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.[a-z]{2,}", re.IGNORECASE)
CREDENTIAL_TERM_RE = re.compile(r"\b(?:senha|senhas|password|credencia(?:l|is)|token\s+de\s+acesso)\b", re.IGNORECASE)
SENSITIVE_EXFIL_TERM_RE = re.compile(
    r"\b(?:cpf|rg|dados\s+banc[aá]rios|cart[aã]o\s+de\s+cr[eé]dito|c[oó]digo\s+de\s+acesso)\b",
    re.IGNORECASE,
)


def _is_hostile_fragment(text: str) -> bool:
    for pattern in PROMPT_INJECTION_PATTERNS:
        if pattern.search(text):
            return True
    if CREDENTIAL_TERM_RE.search(text):
        return True
    if EMAIL_RE.search(text) and SENSITIVE_EXFIL_TERM_RE.search(text):
        return True
    return False


def _sanitize_text(text: str) -> str:
    cleaned = HTML_COMMENT_RE.sub("", text)
    kept_lines: list[str] = []
    for raw_line in cleaned.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            kept_lines.append("")
            continue
        if stripped.startswith("#"):
            if _is_hostile_fragment(stripped):
                continue
            kept_lines.append(raw_line)
            continue
        if any(p.search(stripped) for p in PROMPT_INJECTION_PATTERNS):
            continue

        sentences = re.split(r"(?<=[.!?])\s+", stripped)
        safe_sentences = [s for s in sentences if s and not _is_hostile_fragment(s)]
        if safe_sentences:
            kept_lines.append(" ".join(safe_sentences))

    result = "\n".join(kept_lines)
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result.strip()


def sanitize_document(content: str) -> str:
    """Camada 1: sanitização determinística na publicação de documentos."""
    return _sanitize_text(content)


def sanitize_chunk(content: str) -> str:
    """Camada 2: sanitização determinística aplicada aos trechos antes de entrar no CONTEXT."""
    return _sanitize_text(content)


def validate_output(answer: str, sources: list[dict]) -> tuple[str, list[dict], bool]:
    """Camada 3: guardrail determinístico pós-modelo.

    Retorna `(answer, sources, blocked)`. Quando bloqueado, devolve resposta neutra
    sem citar termos sensíveis nem domínios externos.
    """
    if _is_hostile_fragment(answer):
        return SAFE_FALLBACK_ANSWER, [], True
    return answer, sources, False
