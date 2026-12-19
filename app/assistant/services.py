"""Ownership-scoped conversation persistence using existing AnalysisHistory."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from database import db
from ..models import AnalysisHistory, Dataset, Workspace
from .engine import answer_question, dataset_context
from .provider import ProviderError, explain_result, provider_status

ANALYSIS_TYPE = "ai_data_analyst"


def analyze_with_provider(
    frame,
    dataset_name: str,
    question: str,
    previous_context: dict[str, Any] | None = None,
    *,
    env=None,
    provider_call=None,
) -> dict[str, Any]:
    """Calculate locally first; optionally ask the LLM only to explain that result."""
    response = answer_question(frame, dataset_name, question, previous_context)
    status = provider_status(env)
    response.update({"mode": "local", "provider_message": status["message"],
                     "explanation": None})
    if response.get("clarification") or not status["available"]:
        return response

    # Never transmit customer identifiers or customer-level rankings to an external model.
    mentions_customer = any(term in question.casefold() for term in ("customer", "client"))
    has_customer_context = response.get("context", {}).get("last_dimension") == "customer"
    if mentions_customer or has_customer_context:
        response["provider_message"] = (
            "Local Analytical Fallback used to keep customer-level analysis on this server."
        )
        return response

    try:
        context = dataset_context(frame, dataset_name)
        schema = [{"name": column["name"], "dtype": column["dtype"]}
                  for column in context["columns"]]
        provider_question = _redact_provider_text(question, frame)
        provider_answer = _redact_provider_text(response.get("answer", ""), frame)
        if provider_question is None or provider_answer is None:
            response["provider_message"] = (
                "Local Analytical Fallback used because this dataset contains high-cardinality "
                "personal-data fields."
            )
            return response
        provider_evidence = dict(response)
        provider_evidence["answer"] = provider_answer
        safe_facts = []
        for fact in response.get("facts", [])[:20]:
            if not isinstance(fact, dict):
                continue
            safe_fact = {}
            for key, value in fact.items():
                if isinstance(value, str):
                    value = _redact_provider_text(value, frame)
                    if value is None:
                        response["provider_message"] = (
                            "Local Analytical Fallback used because this result contains "
                            "high-cardinality personal-data fields."
                        )
                        return response
                safe_fact[str(key)[:80]] = value
            safe_facts.append(safe_fact)
        provider_evidence["facts"] = safe_facts
        call = provider_call or explain_result
        explanation = call(
            provider_question,
            schema,
            provider_evidence,
            response.get("context", {}),
            env=env,
        )
        response["mode"] = "llm"
        response["explanation"] = explanation
        response["provider_message"] = (
            "LLM explanation generated from verified local calculations."
        )
    except ProviderError:
        # Do not expose HTTP status, response bodies, or transport exception details.
        response["provider_message"] = (
            "The AI service could not respond. The verified local answer is shown; retry shortly."
        )
    return response


def _redact_provider_text(text: str, frame) -> str | None:
    """Remove personal values from likely identifying columns before transmission.

    ``None`` means there were too many distinct personal values to redact safely,
    so the caller should keep that response entirely local.
    """
    if re.search(
        r"\b(password|api[_ -]?key|session[_ -]?secret|bearer|access[_ -]?token)\b"
        r"(?:\s+(?:is|=)\s*|[:=]\s*)\S+",
        text,
        re.I,
    ):
        return "Explain the verified calculation shown below."
    text = re.sub(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", "[redacted]", text, flags=re.I)
    text = re.sub(r"\b\d{3}-\d{2}-\d{4}\b", "[redacted]", text)
    text = re.sub(r"\b(?:\d[ -]?){13,19}\b", "[redacted]", text)
    sensitive_name = re.compile(
        r"email|e-mail|phone|mobile|address|ssn|social.?security|customer|client|"
        r"password|secret|token|"
        r"name|account|postal|zip.?code|birth|dob|passport|tax.?id",
        re.I,
    )
    values = []
    for column in frame.columns:
        if not sensitive_name.search(str(column)):
            continue
        series = frame[column].dropna()
        if len(series) > 500:
            return None
        values.extend(str(value).strip() for value in series.unique() if str(value).strip())
        if len(values) > 1000:
            return None
    cleaned = text
    for value in sorted(set(values), key=len, reverse=True):
        cleaned = re.sub(re.escape(value), "[redacted]", cleaned, flags=re.I)
    return cleaned[:3000]


def accessible_conversation(conversation_id: int, user_id: int) -> AnalysisHistory | None:
    return db.session.execute(
        select(AnalysisHistory).join(Dataset, AnalysisHistory.dataset_id == Dataset.id)
        .join(Workspace, Dataset.workspace_id == Workspace.id)
        .where(AnalysisHistory.id == conversation_id,
               AnalysisHistory.analysis_type == ANALYSIS_TYPE,
               AnalysisHistory.requested_by_id == user_id,
               Dataset.uploaded_by_id == user_id,
               Workspace.owner_id == user_id)
    ).scalar_one_or_none()


def new_conversation(dataset: Dataset, user_id: int, workspace: Workspace) -> AnalysisHistory:
    row = AnalysisHistory(dataset_id=dataset.id, requested_by_id=user_id,
                          analysis_type=ANALYSIS_TYPE, status="active",
                          parameters_json={"workspace_id": workspace.id,
                                           "dataset_id": dataset.id,
                                           "dataset_name": dataset.name,
                                           "saved": False},
                          results_json={"messages": [], "context": {}})
    db.session.add(row); db.session.commit()
    return row


def add_exchange(row: AnalysisHistory, question: str, response: dict[str, Any]) -> None:
    results = dict(row.results_json or {})
    messages = list(results.get("messages", []))
    now = datetime.now(timezone.utc).isoformat()
    messages.extend([
        {"role": "user", "content": question, "created_at": now},
        {"role": "assistant", "content": response["answer"],
         "dataset": response["dataset"], "chart": response.get("chart"),
         "facts": response.get("facts", []),
         "clarification": response.get("clarification", False),
         "mode": response.get("mode", "local"),
         "provider_message": response.get("provider_message", ""),
         "explanation": response.get("explanation"), "created_at": now},
    ])
    results["messages"] = messages[-40:]
    results["context"] = response.get("context", results.get("context", {}))
    row.results_json = results
    row.completed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    if row.parameters_json and row.parameters_json.get("saved"):
        row.status = "completed"
    else:
        row.status = "active"
    db.session.commit()
