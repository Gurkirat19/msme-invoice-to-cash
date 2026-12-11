"""FastAPI AI microservice: invoice extraction via a LangChain LCEL chain.

Chain shape (genuine LangChain, keyless-safe):
    PromptTemplate -> RunnableLambda(engine) -> PydanticOutputParser-ish
    validation against ExtractionResult

Engine selection:
- If OPENAI_API_KEY is set, an LLM structured-output call
  would run here (integration point documented in README; no key is bundled
  and none is required for demo/tests).
- Otherwise the deterministic rules parser runs, and its output is still
  validated through the same Pydantic schema, so downstream code cannot
  tell the difference except via the `engine` field.
Cross-check: when both run, money-field disagreement forces human review.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI  # noqa: E402
from langchain_core.output_parsers import PydanticOutputParser  # noqa: E402
from langchain_core.prompts import PromptTemplate  # noqa: E402
from langchain_core.runnables import RunnableLambda  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from extraction.parser import extract_invoice  # noqa: E402

log = logging.getLogger("ai_service")
app = FastAPI(title="Invoice-to-Cash AI Service", version="1.0.0")
_METRICS = {"extractions": 0, "reviews_flagged": 0, "total_ms": 0.0}


class ExtractionResult(BaseModel):
    invoice_number: Optional[str] = None
    invoice_date: Optional[str] = None
    due_date: Optional[str] = None
    seller_name: Optional[str] = None
    seller_gstin: Optional[str] = None
    buyer_name: Optional[str] = None
    buyer_gstin: Optional[str] = None
    subtotal: Optional[str] = None
    cgst: Optional[str] = None
    sgst: Optional[str] = None
    igst: Optional[str] = None
    total: Optional[str] = None
    currency: str = "INR"
    hsn_codes: list[str] = Field(default_factory=list)
    confidence: dict[str, float] = Field(default_factory=dict)
    overall_confidence: float = 0.0
    needs_review: bool = True
    warnings: list[str] = Field(default_factory=list)
    engine: str = "rules-fallback"


class ExtractRequest(BaseModel):
    text: str


PARSER = PydanticOutputParser(pydantic_object=ExtractionResult)
PROMPT = PromptTemplate(
    template=("Extract the GST invoice fields as JSON matching the schema. "
              "Never invent values; use null when absent.\n"
              "{format_instructions}\n\nInvoice:\n{text}"),
    input_variables=["text"],
    partial_variables={"format_instructions":
                       PARSER.get_format_instructions()},
)


def _trace(name: str, payload: dict) -> None:
    """Langfuse tracing hook: real when keys exist, no-op otherwise."""
    if not os.environ.get("LANGFUSE_PUBLIC_KEY"):
        return
    try:  # pragma: no cover - requires external keys
        from langfuse import Langfuse
        Langfuse().trace(name=name, input=payload)
    except Exception:  # tracing must never break extraction
        log.exception("langfuse trace failed")


def _llm_extract(rendered_prompt: str) -> ExtractionResult | None:
    """Optional LLM engine (OpenAI JSON mode). Returns None on any failure
    so extraction degrades to the deterministic engine, never to an error."""
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        return None
    try:
        import httpx
        resp = httpx.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"model": os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
                  "response_format": {"type": "json_object"},
                  "messages": [{"role": "user",
                                "content": rendered_prompt}]},
            timeout=30)
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        result = ExtractionResult(**json.loads(content))
        result.engine = "llm-openai"
        return result
    except Exception:
        log.exception("LLM extraction failed, falling back to rules")
        return None


def _engine(inputs: dict) -> ExtractionResult:
    # inputs["text"] is the rendered LangChain prompt; raw_text rides
    # alongside for the keyless engine. When both engines run, money-field
    # disagreement forces human review instead of trusting either side.
    rules = ExtractionResult(**extract_invoice(inputs["raw_text"]))
    llm = _llm_extract(inputs["text"])
    if llm is None:
        return rules
    for field in ("total", "subtotal"):
        if getattr(llm, field) != getattr(rules, field):
            llm.needs_review = True
            llm.warnings.append(
                f"LLM/rules disagreement on {field}: "
                f"{getattr(llm, field)} vs {getattr(rules, field)}")
    return llm


CHAIN = (
    RunnableLambda(lambda req: {"text": PROMPT.format(text=req["text"]),
                                "raw_text": req["text"]})
    | RunnableLambda(_engine)
)


@app.get("/health")
def health():
    return {"status": "ok", "service": "ai-service",
            "llm_configured": bool(os.environ.get("OPENAI_API_KEY"))}


@app.get("/metrics")
def metrics():
    n = _METRICS["extractions"]
    return {**_METRICS,
            "avg_ms": round(_METRICS["total_ms"] / n, 2) if n else 0.0}


@app.post("/extract", response_model=ExtractionResult)
def extract(req: ExtractRequest):
    started = time.perf_counter()
    result = CHAIN.invoke({"text": req.text})
    elapsed = (time.perf_counter() - started) * 1000
    _METRICS["extractions"] += 1
    _METRICS["total_ms"] += elapsed
    if result.needs_review:
        _METRICS["reviews_flagged"] += 1
    _trace("invoice-extract", {"chars": len(req.text),
                               "needs_review": result.needs_review})
    log.info("extract chars=%d review=%s ms=%.1f",
             len(req.text), result.needs_review, elapsed)
    return result
