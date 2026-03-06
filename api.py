"""
REST API for CRM target list and analyst.
- POST /query: single-turn query (legacy).
- POST /analyze: agentic analyst with tools (get_schema, get_distinct_values, etc.).
Run: uvicorn api:app --reload
"""
from typing import List, Optional
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from engine import generate_query, get_client, run_analyst_agent

app = FastAPI(
    title="CRM AI Analyst API",
    description="Natural language to BigQuery SQL. POST /analyze for agentic analyst with tools.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class QueryRequest(BaseModel):
    text: str
    provider: Optional[str] = None
    model: Optional[str] = None
    benchmark: bool = False


class QueryResponse(BaseModel):
    response: str
    query: Optional[str] = None
    benchmark: Optional[dict] = None


class AnalyzeRequest(BaseModel):
    text: str
    provider: Optional[str] = None
    model: Optional[str] = None
    benchmark: bool = False


class AnalyzeResponse(BaseModel):
    response: str
    query: Optional[str] = None
    steps: List[dict] = Field(default_factory=list)
    benchmark: Optional[dict] = None
    validation: Optional[dict] = None


@app.get("/")
def root():
    return {
        "message": "CRM AI Analyst API",
        "docs": "/docs",
        "usage": "POST /query or POST /analyze with body: {\"text\": \"...\"}",
    }


@app.post("/query", response_model=QueryResponse)
def post_query(req: QueryRequest):
    if not req.text or not req.text.strip():
        raise HTTPException(status_code=400, detail="text is required")
    try:
        llm_config = {"provider": req.provider, "model": req.model}
        client = get_client(llm_config=llm_config)
        if not client:
            raise HTTPException(
                status_code=503,
                detail="No LLM client available. Check OPENAI_API_KEY for OpenAI or Ollama settings.",
            )
        full_response, extracted_sql, benchmark = generate_query(
            req.text.strip(),
            llm_config=llm_config,
            return_benchmark=req.benchmark,
        )
        return QueryResponse(response=full_response, query=extracted_sql, benchmark=benchmark)
    except ValueError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"OpenAI error: {e}")


@app.post("/analyze", response_model=AnalyzeResponse)
def post_analyze(req: AnalyzeRequest):
    if not req.text or not req.text.strip():
        raise HTTPException(status_code=400, detail="text is required")
    try:
        llm_config = {"provider": req.provider, "model": req.model}
        client = get_client(llm_config=llm_config)
        if not client:
            raise HTTPException(
                status_code=503,
                detail="No LLM client available. Check OPENAI_API_KEY for OpenAI or Ollama settings.",
            )
        response, steps, extracted_sql, benchmark = run_analyst_agent(
            req.text.strip(),
            llm_config=llm_config,
            return_benchmark=True,
        )
        validation = None
        if benchmark:
            validation = {
                "passed": benchmark.get("validation_passed"),
                "action": benchmark.get("validation_action"),
                "reason": benchmark.get("validation_reason"),
                "rule_checks": benchmark.get("rule_checks", []),
            }
        out_benchmark = benchmark if req.benchmark else None
        return AnalyzeResponse(response=response, query=extracted_sql, steps=steps, benchmark=out_benchmark, validation=validation)
    except ValueError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"OpenAI error: {e}")
