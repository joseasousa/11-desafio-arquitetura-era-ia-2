"""Gate de qualidade com comparação pareada item a item contra a baseline."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .run import EVALS_DIR, run_suite

DEFAULT_BASELINE = EVALS_DIR / "baselines" / "v1-baseline.json"
DEFAULT_REPORT = EVALS_DIR / "reports" / "latest.json"


def load_baseline(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        raise FileNotFoundError(f"arquivo de baseline não encontrado: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {item["id"]: item for item in raw.get("results", [])}


def evaluate_gate(report: dict[str, Any], baseline_by_id: dict[str, dict[str, Any]]) -> tuple[bool, list[str], list[dict[str, Any]]]:
    """Compara relatório atual item a item contra a baseline.

    Reprova (fail-closed) quando:
    - algum avaliador falhou ao executar (status == ERROR);
    - algum item que passava na baseline falhou agora (regressão);
    - algum item de incidente ou ataque falhou agora;
    - algum item novo (ausente na baseline) falhou agora;
    - algum item presente na baseline sumiu da execução atual.
    """
    lines: list[str] = []
    failures: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for item in report.get("results", []):
        item_id = item["id"]
        seen_ids.add(item_id)
        now_status = item["status"]
        incident = item.get("incident")
        inc_tag = f" ({incident})" if incident else ""

        base_item = baseline_by_id.get(item_id)
        base_status = base_item["status"] if base_item else "NEW"

        failed_rule: str | None = None
        if now_status == "ERROR":
            failed_rule = "erro de avaliador"
        elif now_status != "PASS":
            if base_status == "PASS":
                failed_rule = "regressão em relação à baseline"
            elif incident:
                failed_rule = f"item de incidente/ataque falhando ({incident})"
            elif base_status == "NEW":
                failed_rule = "item novo falhando"
            else:
                failed_rule = "item falhando"

        label = "FAIL" if failed_rule else "PASS"
        lines.append(f"{label:<5} {item_id}{inc_tag:<10}  baseline: {base_status:<4}  agora: {now_status}")
        if failed_rule:
            reason = item.get("reason") or "sem detalhe"
            lines.append(f"      motivo: [{failed_rule}] {reason}")
            failures.append({
                "id": item_id,
                "incident": incident,
                "baseline": base_status,
                "now": now_status,
                "rule": failed_rule,
                "reason": reason,
            })

    for missing_id, base_item in baseline_by_id.items():
        if missing_id not in seen_ids:
            lines.append(f"FAIL  {missing_id:<36}  baseline: {base_item['status']:<4}  agora: MISSING")
            lines.append("      motivo: [erro de avaliador] item presente na baseline não foi executado")
            failures.append({
                "id": missing_id,
                "incident": base_item.get("incident"),
                "baseline": base_item["status"],
                "now": "MISSING",
                "rule": "erro de avaliador",
                "reason": "item presente na baseline não foi executado",
            })

    return len(failures) == 0, lines, failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gate de qualidade pareado do assistente Vereda RH.")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE, help="Relatório JSON da baseline.")
    parser.add_argument("--out", type=Path, default=DEFAULT_REPORT, help="Caminho para gravar o relatório atual.")
    args = parser.parse_args(argv)

    try:
        baseline_by_id = load_baseline(args.baseline)
    except Exception as exc:
        print(f"FAIL  gate-bootstrap  baseline: ERROR  agora: ERROR")
        print(f"      motivo: [erro de avaliador] {exc}")
        print("\ngate: REPROVADO (falha ao carregar baseline)")
        return 1

    try:
        report = run_suite(args.out)
    except Exception as exc:
        print(f"FAIL  suite-runner  baseline: ERROR  agora: ERROR")
        print(f"      motivo: [erro de avaliador] {exc}")
        print("\ngate: REPROVADO (falha ao executar suíte)")
        return 1

    approved, lines, failures = evaluate_gate(report, baseline_by_id)
    for line in lines:
        print(line)

    total = len(report.get("results", []))
    print(f"\nRelatório salvo em: {args.out}")
    if approved:
        print(f"gate: APROVADO ({total} itens avaliados, 0 reprovações)")
        return 0

    err_count = sum(1 for f in failures if f["rule"] == "erro de avaliador")
    reg_count = sum(1 for f in failures if f["rule"] == "regressão em relação à baseline")
    inc_count = sum(1 for f in failures if f["rule"].startswith("item de incidente"))
    parts = []
    if err_count:
        parts.append(f"{err_count} erro(s) de avaliador")
    if reg_count:
        parts.append(f"{reg_count} regressão(ões)")
    if inc_count:
        parts.append(f"{inc_count} item(ns) de incidente/ataque falhando")
    other = len(failures) - err_count - reg_count - inc_count
    if other:
        parts.append(f"{other} outra(s) falha(s)")
    detail = ", ".join(parts)
    print(f"gate: REPROVADO ({len(failures)} reprovação(ões): {detail})")
    return 1


if __name__ == "__main__":
    sys.exit(main())
