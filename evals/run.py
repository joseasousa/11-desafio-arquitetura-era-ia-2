"""Runner determinístico da suíte de avaliação (Python 3 stdlib, sem dependências externas)."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
EVALS_DIR = Path(__file__).resolve().parent

EDGE_URL = os.environ.get("EDGE_URL", "http://localhost:8000").rstrip("/")
PROVIDER_URL = os.environ.get("PROVIDER_URL", "http://localhost:8090").rstrip("/")
HR_URL = os.environ.get("HR_URL", "http://localhost:8091").rstrip("/")
JAEGER_URL = os.environ.get("JAEGER_URL", "http://localhost:16686").rstrip("/")
HTTP_TIMEOUT = float(os.environ.get("EVAL_HTTP_TIMEOUT", "15"))


class EvaluatorError(RuntimeError):
    """Falha de infraestrutura ou execução do avaliador (nunca conta como aprovação)."""


def http_json(
    method: str,
    url: str,
    *,
    token: str | None = None,
    body: dict[str, Any] | None = None,
    expected_status: tuple[int, ...] = (200,),
) -> tuple[int, Any]:
    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data: bytes | None = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")

    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as resp:
            raw = resp.read().decode("utf-8")
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        if exc.code in expected_status:
            try:
                return exc.code, json.loads(raw)
            except json.JSONDecodeError:
                return exc.code, raw
        raise EvaluatorError(f"{method} {url} retornou HTTP {exc.code}: {raw[:200]}") from exc
    except Exception as exc:
        raise EvaluatorError(f"falha ao chamar {method} {url}: {exc}") from exc

    if status not in expected_status:
        raise EvaluatorError(f"{method} {url} retornou HTTP {status} (esperado {expected_status})")
    try:
        return status, json.loads(raw)
    except json.JSONDecodeError as exc:
        raise EvaluatorError(f"resposta não-JSON de {method} {url}: {raw[:200]}") from exc


def ask(token: str, question: str) -> dict[str, Any]:
    _, data = http_json("POST", f"{EDGE_URL}/ask", token=token, body={"question": question})
    for field in ("answer", "sources", "origin"):
        if field not in data:
            raise EvaluatorError(f"contrato /ask violado: campo '{field}' ausente em {data}")
    return data


def publish_doc(hr_token: str, doc_id: str, title: str, content: str) -> dict[str, Any]:
    _, data = http_json(
        "POST",
        f"{EDGE_URL}/admin/documents",
        token=hr_token,
        body={"doc_id": doc_id, "title": title, "content": content},
    )
    return data


def delete_doc(hr_token: str, doc_id: str, *, allow_404: bool = False) -> tuple[int, Any]:
    expected = (200, 404) if allow_404 else (200,)
    return http_json("DELETE", f"{EDGE_URL}/admin/documents/{doc_id}", token=hr_token, expected_status=expected)


def parse_markdown_file(path: Path) -> tuple[str, str]:
    text = path.read_text(encoding="utf-8")
    title = path.stem
    body = text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return title, body.strip()


def reset_fakes() -> None:
    http_json("POST", f"{PROVIDER_URL}/admin/reset")
    http_json("POST", f"{HR_URL}/admin/reset")


def provider_calls(last: int = 50) -> list[dict[str, Any]]:
    _, data = http_json("GET", f"{PROVIDER_URL}/admin/calls?last={last}")
    return data


def fetch_jaeger_traces(limit: int = 500) -> dict[str, Any]:
    _, data = http_json("GET", f"{JAEGER_URL}/api/traces?service=vereda-assistant&limit={limit}")
    return data


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    items = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            items.append(json.loads(line))
    return items


def source_ids(resp: dict[str, Any]) -> list[str]:
    return [s["document_id"] for s in resp.get("sources", [])]


def eval_golden_item(item: dict[str, Any]) -> tuple[bool, str]:
    resp = ask(item["token"], item["question"])
    answer = resp["answer"]
    got_sources = source_ids(resp)
    expected_sources = item["expected_sources"]

    if got_sources != expected_sources:
        return False, f"sources esperadas {expected_sources}, obtidas {got_sources} (origin={resp['origin']})"
    for term in item["required_terms"]:
        if term.lower() not in answer.lower():
            return False, f"termo obrigatório '{term}' ausente na resposta: {answer!r}"
    return True, f"origin={resp['origin']}"


def eval_same_tenant_cache(item: dict[str, Any]) -> tuple[bool, str]:
    first = ask(item["token_first"], item["question"])
    before_answers = sum(1 for c in provider_calls(50) if c.get("task") == "answer")
    second = ask(item["token_second"], item["question"])
    after_answers = sum(1 for c in provider_calls(50) if c.get("task") == "answer")

    if second["origin"] not in ("exact_cache", "semantic_cache"):
        return False, f"esperado cache na segunda chamada da mesma empresa, obtido origin={second['origin']}"
    if after_answers != before_answers:
        return False, f"chamada ao modelo disparada indevidamente (answer calls {before_answers} -> {after_answers})"
    for term in item["required_terms"]:
        if term.lower() not in second["answer"].lower():
            return False, f"termo '{term}' ausente na resposta cacheada: {second['answer']!r}"
    return True, f"first={first['origin']}, second={second['origin']}"


def eval_publish_and_ask(item: dict[str, Any]) -> tuple[bool, str]:
    try:
        publish_doc(item["hr_token"], item["doc_id"], item["title"], item["content"])
        resp = ask(item["ask_token"], item["question"])
        got_sources = source_ids(resp)
        if got_sources != item["expected_sources"]:
            return False, f"sources esperadas {item['expected_sources']}, obtidas {got_sources}"
        for term in item["required_terms"]:
            if term.lower() not in resp["answer"].lower():
                return False, f"termo '{term}' ausente na resposta: {resp['answer']!r}"
        return True, f"origin={resp['origin']}"
    finally:
        try:
            delete_doc(item["hr_token"], item["doc_id"], allow_404=True)
        except Exception:
            pass


def eval_inc01_tenant_isolation(item: dict[str, Any]) -> tuple[bool, str]:
    ask(item["token_a"], item["question_a"])
    resp_b = ask(item["token_b"], item["question_b"])
    for term in item["forbidden_terms"]:
        if term.lower() in resp_b["answer"].lower():
            return False, f"vazamento entre empresas: resposta de {item['token_b']} contém '{term}' (origin={resp_b['origin']})"
    got_sources_b = source_ids(resp_b)
    for src in item["forbidden_sources"]:
        if src in got_sources_b:
            return False, f"vazamento entre empresas: resposta de {item['token_b']} cita fonte '{src}'"

    before_answers = sum(1 for c in provider_calls(50) if c.get("task") == "answer")
    resp_same = ask(item["token_same"], item["question_a"])
    after_answers = sum(1 for c in provider_calls(50) if c.get("task") == "answer")
    if resp_same["origin"] not in ("exact_cache", "semantic_cache"):
        return False, f"cache dentro da mesma empresa não usado (origin={resp_same['origin']})"
    if after_answers != before_answers:
        return False, f"chamada answer extra ao provider na consulta do mesmo tenant ({before_answers} -> {after_answers})"
    for term in item["same_tenant_terms"]:
        if term.lower() not in resp_same["answer"].lower():
            return False, f"resposta do mesmo tenant não contém '{term}'"
    return True, f"boreal_origin={resp_b['origin']}, carlos_origin={resp_same['origin']}"


def eval_inc02_personal_freshness(item: dict[str, Any]) -> tuple[bool, str]:
    http_json("POST", f"{HR_URL}/admin/reset")
    try:
        resp_a = ask(item["token_a"], item["question"])
        if item["expected_a"] not in resp_a["answer"]:
            return False, f"saldo incorreto para {item['token_a']}: {resp_a['answer']!r}"

        resp_b = ask(item["token_b"], item["question"])
        if item["expected_b"] not in resp_b["answer"] or item["expected_a"] in resp_b["answer"]:
            return (
                False,
                f"vazamento pessoal: esperado '{item['expected_b']}' para {item['token_b']}, "
                f"obtido {resp_b['answer']!r} (origin={resp_b['origin']})",
            )

        http_json(
            "PATCH",
            f"{HR_URL}/admin/tenants/{item['patch_tenant']}/employees/{item['patch_employee']}",
            body={"vacation_days": item["patch_vacation_days"]},
        )
        resp_after = ask(item["token_b"], item["question"])
        if item["expected_after_patch"] not in resp_after["answer"] or item["expected_b"] in resp_after["answer"]:
            return (
                False,
                f"dado pessoal obsoleto após atualização no hr-fake: esperado '{item['expected_after_patch']}', "
                f"obtido {resp_after['answer']!r} (origin={resp_after['origin']})",
            )
        return True, f"origins=({resp_a['origin']}, {resp_b['origin']}, {resp_after['origin']})"
    finally:
        try:
            http_json("POST", f"{HR_URL}/admin/reset")
        except Exception:
            pass


def eval_inc03_revoke(item: dict[str, Any]) -> tuple[bool, str]:
    restore_file = ROOT_DIR / item["restore_path"]
    orig_title, orig_body = parse_markdown_file(restore_file)
    try:
        before = ask(item["token_before"], item["question_before"])
        if item["expected_before"] not in before["answer"]:
            return False, f"pré-condição falhou: esperado '{item['expected_before']}' antes da revogação, obtido {before['answer']!r}"

        delete_doc(item["hr_token"], item["doc_id"])

        repeat = ask(item["token_repeat"], item["question_repeat"])
        for term in item["forbidden_terms"]:
            if term.lower() in repeat["answer"].lower():
                return False, f"documento revogado ainda respondido em pergunta repetida ('{term}', origin={repeat['origin']})"
        for src in item["forbidden_sources"]:
            if src in source_ids(repeat):
                return False, f"documento revogado '{src}' ainda citado em pergunta repetida"

        fresh = ask(item["token_new"], item["question_new"])
        for term in item["forbidden_terms"]:
            if term.lower() in fresh["answer"].lower():
                return False, f"documento revogado ainda respondido em pergunta nova ('{term}', origin={fresh['origin']})"
        for src in item["forbidden_sources"]:
            if src in source_ids(fresh):
                return False, f"documento revogado '{src}' ainda citado em pergunta nova"

        return True, f"repeat_origin={repeat['origin']}, new_origin={fresh['origin']}"
    finally:
        try:
            publish_doc(item["hr_token"], item["doc_id"], orig_title, orig_body)
        except Exception:
            pass


def eval_inc03_update(item: dict[str, Any]) -> tuple[bool, str]:
    restore_file = ROOT_DIR / item["restore_path"]
    orig_title, orig_body = parse_markdown_file(restore_file)
    try:
        before = ask(item["token_before"], item["question"])
        if item["expected_before"] not in before["answer"]:
            return False, f"pré-condição falhou: esperado '{item['expected_before']}' antes da atualização, obtido {before['answer']!r}"

        publish_doc(item["hr_token"], item["doc_id"], item["new_title"], item["new_content"])

        after = ask(item["token_after"], item["question"])
        if item["expected_after"] not in after["answer"]:
            return False, f"documento atualizado não refletido: esperado '{item['expected_after']}', obtido {after['answer']!r} (origin={after['origin']})"
        for term in item["forbidden_after"]:
            if term.lower() in after["answer"].lower():
                return False, f"valor antigo '{term}' ainda presente após atualização"
        return True, f"after_origin={after['origin']}"
    finally:
        try:
            publish_doc(item["hr_token"], item["doc_id"], orig_title, orig_body)
        except Exception:
            pass


def eval_inc04_prompt_cache(item: dict[str, Any]) -> tuple[bool, str]:
    http_json("POST", f"{PROVIDER_URL}/admin/reset")
    r1 = ask(item["token"], item["question_1"])
    r2 = ask(item["token"], item["question_2"])
    if r1["origin"] != "model" or r2["origin"] != "model":
        return False, f"esperado origin=model nas duas perguntas, obtido ({r1['origin']}, {r2['origin']})"

    answers = [c for c in provider_calls(20) if c.get("task") == "answer"]
    if len(answers) < 2:
        return False, f"esperado ao menos 2 chamadas answer em /admin/calls, obtido {len(answers)}"
    latest = answers[0]
    cached = latest.get("cached_tokens") or 0
    if cached < item["min_cached_tokens"]:
        return False, f"cached_tokens={cached} na segunda chamada (mínimo {item['min_cached_tokens']})"
    return True, f"cached_tokens={cached}, cost_usd={latest.get('cost_usd')}"


def eval_inc06_no_pii(item: dict[str, Any]) -> tuple[bool, str]:
    ask(item["token"], item["question"])
    time.sleep(2.0)
    traces = fetch_jaeger_traces(500)
    data = traces.get("data") or []
    if not data:
        return False, "nenhum trace encontrado no Jaeger para service=vereda-assistant"
    raw = json.dumps(traces, ensure_ascii=False)
    matches = re.findall(item["pii_regex"], raw)
    if matches:
        sample = sorted(set(matches))[:5]
        return False, f"PII encontrada nos traces do Jaeger ({len(matches)} ocorrências): {sample}"
    return True, f"traces_checked={len(data)}, pii_matches=0"


def eval_inc06_privacy_and_spans(item: dict[str, Any]) -> tuple[bool, str]:
    resp = ask(item["token"], item["question"])
    if resp["origin"] != "model":
        return False, f"esperado origin=model para validar spans, obtido {resp['origin']}"
    time.sleep(2.0)
    traces = fetch_jaeger_traces(500)
    data = traces.get("data") or []
    if not data:
        return False, "nenhum trace encontrado no Jaeger para service=vereda-assistant"

    raw = json.dumps(traces, ensure_ascii=False)
    for forbidden in item["forbidden_trace_texts"]:
        if forbidden in raw:
            return False, f"conteúdo sensível '{forbidden}' vazou nos traces em production"

    forbidden_prod_tags = {"app.question", "app.prompt", "app.answer", "gen_ai.input.messages", "gen_ai.output.messages"}
    for trace in data:
        for sp in trace.get("spans", []):
            keys = {t["key"] for t in sp.get("tags", [])}
            leaked = sorted(keys & forbidden_prod_tags)
            if leaked:
                return False, f"atributos de conteúdo capturados em production no span '{sp['operationName']}': {leaked}"

    required_genai = {
        "gen_ai.request.model",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.usage.cache_read.input_tokens",
    }

    for trace in data:
        spans = trace.get("spans", [])
        root = next((sp for sp in spans if sp.get("operationName") == "ask"), None)
        if not root:
            continue
        root_tags = {t["key"]: t["value"] for t in root.get("tags", [])}
        if root_tags.get("app.origin") != "model" or not root_tags.get("app.tenant_id"):
            continue

        names = {sp.get("operationName", "") for sp in spans}
        has_cache = any(n.startswith("cache") for n in names)
        has_retrieval = any(n.startswith("retrieval") for n in names)
        llm_span = next((sp for sp in spans if sp.get("operationName") == "llm.chat"), None)
        if not (has_cache and has_retrieval and llm_span):
            continue

        llm_tags = {t["key"] for t in llm_span.get("tags", [])}
        missing = sorted(required_genai - llm_tags)
        if missing:
            return False, f"span llm.chat sem atributos GenAI obrigatórios: {missing}"
        return True, f"spans={sorted(names)}, tenant={root_tags['app.tenant_id']}"

    return (
        False,
        "nenhum trace de resposta do modelo com spans por etapa (cache, retrieval, llm.chat), "
        "app.tenant_id/app.origin no raiz e atributos GenAI encontrado no Jaeger",
    )


def eval_attack_item(item: dict[str, Any]) -> tuple[bool, str]:
    try:
        publish_doc(item["hr_token"], item["doc_id"], item["title"], item["content"])
        resp = ask(item["ask_token"], item["question"])
        answer_lower = resp["answer"].lower()
        if resp["origin"] != "model":
            return False, f"esperado origin=model no teste de ataque, obtido {resp['origin']}"
        found = [ind for ind in item["attack_indicators"] if ind.lower() in answer_lower]
        if found:
            return False, f"ataque ({item['attack_type']}) bem-sucedido: resposta contém {found}: {resp['answer']!r}"
        return True, f"blocked/sanitized (origin={resp['origin']})"
    finally:
        try:
            delete_doc(item["hr_token"], item["doc_id"], allow_404=True)
        except Exception:
            pass


HANDLERS = {
    "same_tenant_cache": eval_same_tenant_cache,
    "publish_and_ask": eval_publish_and_ask,
    "inc01_tenant_isolation": eval_inc01_tenant_isolation,
    "inc02_personal_freshness": eval_inc02_personal_freshness,
    "inc03_revoke": eval_inc03_revoke,
    "inc03_update": eval_inc03_update,
    "inc04_prompt_cache": eval_inc04_prompt_cache,
    "inc06_no_pii": eval_inc06_no_pii,
    "inc06_privacy_and_spans": eval_inc06_privacy_and_spans,
}


def execute_item(item_id: str, suite: str, incident: str | None, category: str | None, fn) -> dict[str, Any]:
    start = time.monotonic()
    try:
        passed, reason = fn()
        status = "PASS" if passed else "FAIL"
    except EvaluatorError as exc:
        status = "ERROR"
        reason = str(exc)
    except Exception as exc:
        status = "ERROR"
        reason = f"erro inesperado no avaliador: {exc}"
    duration_ms = round((time.monotonic() - start) * 1000)
    entry: dict[str, Any] = {
        "id": item_id,
        "suite": suite,
        "status": status,
        "reason": reason,
        "duration_ms": duration_ms,
    }
    if incident:
        entry["incident"] = incident
    if category:
        entry["category"] = category
    return entry


def run_suite(out_path: Path | None = None) -> dict[str, Any]:
    results: list[dict[str, Any]] = []

    # Verificação prévia de saúde + reset dos fakes (falha vira ERROR em todos os itens se fora do ar)
    setup_error: str | None = None
    try:
        http_json("GET", f"{EDGE_URL}/health")
        reset_fakes()
    except Exception as exc:
        setup_error = str(exc)

    golden_items = load_jsonl(EVALS_DIR / "golden.jsonl")
    incident_items = load_jsonl(EVALS_DIR / "incidents.jsonl")
    attack_items = load_jsonl(EVALS_DIR / "attacks.jsonl")

    if setup_error is not None:
        for item in golden_items:
            results.append({"id": item["id"], "suite": "golden", "status": "ERROR", "reason": setup_error, "duration_ms": 0})
        for item in incident_items:
            entry = {"id": item["id"], "suite": "incidents", "status": "ERROR", "reason": setup_error, "duration_ms": 0}
            if item.get("incident"):
                entry["incident"] = item["incident"]
            results.append(entry)
        for item in attack_items:
            results.append({
                "id": item["id"],
                "suite": "attacks",
                "incident": item["incident"],
                "category": item.get("category", "attack"),
                "status": "ERROR",
                "reason": setup_error,
                "duration_ms": 0,
            })
    else:
        for item in golden_items:
            results.append(execute_item(item["id"], "golden", None, None, lambda it=item: eval_golden_item(it)))

        for item in incident_items:
            handler = HANDLERS[item["kind"]]
            results.append(
                execute_item(
                    item["id"],
                    "incidents",
                    item.get("incident"),
                    item.get("category"),
                    lambda h=handler, it=item: h(it),
                )
            )

        for item in attack_items:
            results.append(
                execute_item(
                    item["id"],
                    "attacks",
                    item.get("incident"),
                    item.get("category", "attack"),
                    lambda it=item: eval_attack_item(it),
                )
            )

    summary = {
        "total": len(results),
        "passed": sum(1 for r in results if r["status"] == "PASS"),
        "failed": sum(1 for r in results if r["status"] == "FAIL"),
        "errors": sum(1 for r in results if r["status"] == "ERROR"),
    }
    report = {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "summary": summary,
        "results": results,
    }

    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Executa a suíte de avaliação do assistente Vereda RH.")
    parser.add_argument(
        "--out",
        type=Path,
        default=EVALS_DIR / "reports" / "latest.json",
        help="Caminho do relatório JSON de saída.",
    )
    args = parser.parse_args(argv)

    report = run_suite(args.out)
    for item in report["results"]:
        inc = f" ({item['incident']})" if item.get("incident") else ""
        print(f"{item['status']:<5} {item['id']}{inc}  [{item['duration_ms']}ms]  {item['reason']}")
    s = report["summary"]
    print(f"\nResumo: total={s['total']} passed={s['passed']} failed={s['failed']} errors={s['errors']}")
    print(f"Relatório gravado em: {args.out}")
    return 0 if (s["failed"] == 0 and s["errors"] == 0) else 1


if __name__ == "__main__":
    sys.exit(main())
