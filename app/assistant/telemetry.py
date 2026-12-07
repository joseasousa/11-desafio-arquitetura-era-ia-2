"""Traces da aplicação, exportados por OTLP/HTTP para o OpenTelemetry Collector."""

import json
from typing import Any

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from . import config


def is_development() -> bool:
    """Captura de conteúdo (pergunta, mensagens e resposta) só ocorre em development."""
    return config.APP_ENV.strip().lower() == "development"


def serialize_for_trace(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def setup() -> None:
    resource = Resource.create({
        "service.name": config.OTEL_SERVICE_NAME,
        "deployment.environment.name": config.APP_ENV,
    })
    provider = TracerProvider(resource=resource)
    exporter = OTLPSpanExporter(endpoint=f"{config.OTEL_EXPORTER_OTLP_ENDPOINT}/v1/traces")
    provider.add_span_processor(BatchSpanProcessor(exporter, schedule_delay_millis=500))
    trace.set_tracer_provider(provider)


tracer = trace.get_tracer("assistant")
