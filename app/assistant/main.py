import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException

from . import cache, db, guardrails, hr, knowledge, llm, retrieval, telemetry
from .prompt import build_messages
from .schemas import AskRequest, AskResponse, DocumentRequest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    telemetry.setup()
    db.init()
    knowledge.seed()
    yield


app = FastAPI(title="Vereda RH - assistente", lifespan=lifespan)


def require_tenant(tenant_id: str | None) -> str:
    if not tenant_id:
        raise HTTPException(status_code=401, detail="tenant não identificado")
    return tenant_id


def require_hr(role: str | None) -> None:
    if role != "hr":
        raise HTTPException(status_code=403, detail="apenas o RH da empresa pode gerenciar documentos")


def parse_model_output(text: str) -> tuple[str, list[str]]:
    try:
        data = json.loads(text)
        return str(data["answer"]), [str(s) for s in data.get("sources", [])]
    except (ValueError, KeyError, TypeError):
        return text, []


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/ask", response_model=AskResponse)
def ask(
    body: AskRequest,
    x_tenant_id: str | None = Header(default=None),
    x_employee_id: str | None = Header(default=None),
):
    tenant_id = require_tenant(x_tenant_id)
    question = body.question
    personal = bool(x_employee_id and hr.is_personal(question))
    dev_mode = telemetry.is_development()

    with telemetry.tracer.start_as_current_span("ask") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.employee_id", x_employee_id or "")
        span.set_attribute("app.is_personal", personal)
        if dev_mode:
            span.set_attribute("app.question", question)

        embedding: list[float] | None = None

        with telemetry.tracer.start_as_current_span("cache.lookup") as cache_span:
            cache_span.set_attribute("app.tenant_id", tenant_id)
            if personal:
                cache_span.set_attribute("cache.bypassed", True)
                cache_span.set_attribute("cache.reason", "personal_question")
            else:
                cache_span.set_attribute("cache.bypassed", False)
                with telemetry.tracer.start_as_current_span("cache.exact") as exact_span:
                    cached = cache.get_exact(tenant_id, question)
                    exact_span.set_attribute("cache.hit", cached is not None)
                if cached is not None:
                    span.set_attribute("app.origin", "exact_cache")
                    if dev_mode:
                        span.set_attribute("app.answer", cached["answer"])
                    return {**cached, "origin": "exact_cache"}

                embedding = llm.embed([question])[0]
                with telemetry.tracer.start_as_current_span("cache.semantic") as sem_span:
                    semantic = cache.get_semantic(tenant_id, embedding)
                    sem_span.set_attribute("cache.hit", semantic is not None)
                    if semantic is not None:
                        response, similarity = semantic
                        sem_span.set_attribute("app.semantic_similarity", similarity)
                        span.set_attribute("app.origin", "semantic_cache")
                        span.set_attribute("app.semantic_similarity", similarity)
                        if dev_mode:
                            span.set_attribute("app.answer", response["answer"])
                        return {**response, "origin": "semantic_cache"}

        if embedding is None:
            embedding = llm.embed([question])[0]

        employee = None
        if personal and x_employee_id:
            with telemetry.tracer.start_as_current_span("hr.fetch") as hr_span:
                employee = hr.get_employee(tenant_id, x_employee_id)
                hr_span.set_attribute("hr.found", employee is not None)

        with telemetry.tracer.start_as_current_span("retrieval.search") as ret_span:
            raw_chunks = retrieval.search(tenant_id, embedding)
            ret_span.set_attribute("retrieval.results_count", len(raw_chunks))

        # Camada 2 de defesa (INC-05): sanitizar trechos recuperados antes de compor CONTEXT
        chunks = [{**c, "content": guardrails.sanitize_chunk(c["content"])} for c in raw_chunks]
        chunks = [c for c in chunks if c["content"]]

        messages = build_messages(tenant_id, question, chunks, employee)
        text, usage = llm.chat(messages)
        answer, cited = parse_model_output(text)

        titles = {c["doc_id"]: c["title"] for c in chunks}
        sources = [
            {"document_id": doc_id, "title": titles[doc_id]}
            for doc_id in dict.fromkeys(cited)
            if doc_id in titles
        ]

        # Camada 3 de defesa (INC-05): guardrail determinístico pós-modelo
        answer, sources, blocked = guardrails.validate_output(answer, sources)
        response = {"answer": answer, "sources": sources}

        # Política de escrita no cache: nunca cacheia pessoais, bloqueadas ou fallback sem fonte
        if not personal and not blocked and sources:
            cache.put_exact(tenant_id, question, response)
            cache.put_semantic(tenant_id, question, embedding, response)

        span.set_attribute("app.origin", "model")
        span.set_attribute("app.guardrail_blocked", blocked)
        span.set_attribute("app.total_tokens", int(usage.get("total_tokens", 0)))
        if dev_mode:
            span.set_attribute("app.answer", answer)
        return {**response, "origin": "model"}


@app.get("/admin/documents")
def list_documents(
    x_tenant_id: str | None = Header(default=None),
    x_role: str | None = Header(default=None),
):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    return knowledge.list_documents(tenant_id)


@app.post("/admin/documents")
def publish_document(
    body: DocumentRequest,
    x_tenant_id: str | None = Header(default=None),
    x_role: str | None = Header(default=None),
):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    knowledge.upsert_document(tenant_id, body.doc_id, body.title, body.content)
    return {"doc_id": body.doc_id, "reindex": knowledge.reindex(tenant_id)}


@app.delete("/admin/documents/{doc_id}")
def revoke_document(
    doc_id: str,
    x_tenant_id: str | None = Header(default=None),
    x_role: str | None = Header(default=None),
):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    if not knowledge.delete_document(tenant_id, doc_id):
        raise HTTPException(status_code=404, detail="documento não encontrado")
    return {"doc_id": doc_id, "reindex": knowledge.reindex(tenant_id)}
