import httpx

from . import config, telemetry

_client = httpx.Client(
    base_url=config.PROVIDER_BASE_URL,
    headers={"Authorization": f"Bearer {config.PROVIDER_API_KEY}"},
    timeout=20.0,
)


def chat(messages: list[dict]) -> tuple[str, dict]:
    """Devolve o texto gerado e o objeto usage do provider, com span GenAI semconv."""
    with telemetry.tracer.start_as_current_span("llm.chat") as span:
        span.set_attribute("gen_ai.operation.name", "chat")
        span.set_attribute("gen_ai.provider.name", "openai")
        span.set_attribute("gen_ai.request.model", config.CHAT_MODEL)
        if telemetry.is_development():
            span.set_attribute("gen_ai.input.messages", telemetry.serialize_for_trace(messages))

        response = _client.post("/chat/completions", json={"model": config.CHAT_MODEL, "messages": messages})
        response.raise_for_status()
        body = response.json()
        text = body["choices"][0]["message"]["content"]
        usage = body.get("usage", {})
        prompt_details = usage.get("prompt_tokens_details") or {}

        span.set_attribute("gen_ai.usage.input_tokens", int(usage.get("prompt_tokens", 0)))
        span.set_attribute("gen_ai.usage.output_tokens", int(usage.get("completion_tokens", 0)))
        span.set_attribute("gen_ai.usage.cache_read.input_tokens", int(prompt_details.get("cached_tokens", 0)))
        if telemetry.is_development():
            span.set_attribute(
                "gen_ai.output.messages",
                telemetry.serialize_for_trace([{"role": "assistant", "content": text}]),
            )
        return text, usage


def embed(texts: list[str]) -> list[list[float]]:
    with telemetry.tracer.start_as_current_span("llm.embed") as span:
        span.set_attribute("gen_ai.operation.name", "embeddings")
        span.set_attribute("gen_ai.provider.name", "openai")
        span.set_attribute("gen_ai.request.model", config.EMBEDDING_MODEL)
        span.set_attribute("app.embed.batch_size", len(texts))

        response = _client.post("/embeddings", json={"model": config.EMBEDDING_MODEL, "input": texts})
        response.raise_for_status()
        body = response.json()
        usage = body.get("usage", {})
        span.set_attribute("gen_ai.usage.input_tokens", int(usage.get("prompt_tokens", 0)))

        data = sorted(body["data"], key=lambda item: item["index"])
        return [item["embedding"] for item in data]
