"""
telemetry.py — Centralized Observability & OpenTelemetry Tracing Engine.

Provides unified OpenTelemetry TracerProvider, MeterProvider, OTLP/Console
exporters, async span decorators, token usage metrics, circuit breaker events,
and structlog structured logging integration for yani-engine.
"""

from __future__ import annotations

import functools
import json
import os
import sys
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable, Dict, Optional

# Structured logging
import structlog

# OpenTelemetry API
from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SimpleSpanProcessor
from opentelemetry.trace import Span, Status, StatusCode

_TRACER_PROVIDER: Optional[TracerProvider] = None
_METER_PROVIDER: Optional[MeterProvider] = None
_IS_INITIALIZED: bool = False
_ACTIVE_JOURNAL_VAR: ContextVar[Optional[Any]] = ContextVar("yani_active_journal", default=None)
_ACTIVE_JOURNAL_SESSION_VAR: ContextVar[Optional[str]] = ContextVar("yani_active_journal_session", default=None)

# Metric instruments
_TOKEN_COUNTER = None
_LLM_LATENCY_HISTOGRAM = None
_MCP_DURATION_HISTOGRAM = None
_CIRCUIT_BREAKER_COUNTER = None
_CONSENSUS_DISAGREEMENT_COUNTER = None
_CONSENSUS_DISAGREEMENT_TOTAL = 0
_PLANE_T_INPUT_COUNTER = None
_PLANE_T_OUTPUT_COUNTER = None
_PLANE_T_CACHE_READ_COUNTER = None
_PLANE_T_CACHE_WRITE_COUNTER = None
_PLANE_T_SCHEMA_HISTOGRAM = None
_PLANE_T_CACHE_HIT_RATIO_HISTOGRAM = None
_WAVE_TOKEN_METRICS: Dict[str, Dict[str, Any]] = {}


def bind_journal_session(journal: Optional[Any], session_id: Optional[str]) -> None:
    """Bind or unbind an AsyncSessionJournal session per async task via ContextVar."""
    _ACTIVE_JOURNAL_VAR.set(journal)
    _ACTIVE_JOURNAL_SESSION_VAR.set(session_id)


def _journal_sink_processor(logger: Any, method_name: str, event_dict: Dict[str, Any]) -> Dict[str, Any]:
    """Non-blocking structlog processor mirroring structured events to the active journal."""
    active_journal = _ACTIVE_JOURNAL_VAR.get()
    active_sid = _ACTIVE_JOURNAL_SESSION_VAR.get()
    if active_journal is not None and active_sid:
        try:
            payload = dict(event_dict)
            payload.setdefault("level", method_name)
            active_journal.enqueue_event(
                active_sid,
                "telemetry",
                payload,
                critical=False,
            )
        except Exception:
            pass
    return event_dict


def get_logger(name: str = "yani-engine") -> structlog.BoundLogger:
    """Returns a structlog bound logger configured for the application."""
    return structlog.get_logger(name)


def init_telemetry(
    service_name: str = "yani-engine",
    enable_telemetry: bool = False,
    otlp_endpoint: Optional[str] = None,
    log_format: str = "console",
    debug: bool = False,
    in_memory_exporter: Optional[Any] = None,
) -> None:
    """
    Initializes OpenTelemetry TracerProvider, MeterProvider, and structlog.
    If enable_telemetry is False, OpenTelemetry remains in default no-op mode.
    """
    global _TRACER_PROVIDER, _METER_PROVIDER, _IS_INITIALIZED
    global _TOKEN_COUNTER, _LLM_LATENCY_HISTOGRAM, _MCP_DURATION_HISTOGRAM, _CIRCUIT_BREAKER_COUNTER
    global _CONSENSUS_DISAGREEMENT_COUNTER, _CONSENSUS_DISAGREEMENT_TOTAL
    global _PLANE_T_INPUT_COUNTER, _PLANE_T_OUTPUT_COUNTER, _PLANE_T_CACHE_READ_COUNTER
    global _PLANE_T_CACHE_WRITE_COUNTER, _PLANE_T_SCHEMA_HISTOGRAM, _PLANE_T_CACHE_HIT_RATIO_HISTOGRAM
    global _WAVE_TOKEN_METRICS
    _CONSENSUS_DISAGREEMENT_TOTAL = 0
    _WAVE_TOKEN_METRICS = {}

    # 1. Configure structlog
    processors = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        _journal_sink_processor,
    ]
    if log_format == "json":
        processors.append(structlog.processors.JSONRenderer())
    else:
        processors.append(structlog.dev.ConsoleRenderer(colors=sys.stdout.isatty()))

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(20 if not debug else 10),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )

    if not enable_telemetry:
        _IS_INITIALIZED = False
        return

    # 2. Configure OpenTelemetry Resource
    resource = Resource.create(
        {
            "service.name": service_name,
            "service.version": "1.0.0",
            "deployment.environment": os.getenv("YANI_ENV", "development"),
        }
    )

    # 3. Configure TracerProvider & Exporter
    provider = TracerProvider(resource=resource)

    if in_memory_exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(in_memory_exporter))
    elif otlp_endpoint:
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            exporter = OTLPSpanExporter(endpoint=otlp_endpoint, timeout=5)
            provider.add_span_processor(BatchSpanProcessor(exporter))
        except Exception as e:
            get_logger().warning("Failed to initialize OTLP HTTP exporter, falling back to console", error=str(e))
            if debug:
                provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
    elif debug:
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))

    try:
        trace.set_tracer_provider(provider)
    except Exception:
        pass
    _TRACER_PROVIDER = provider

    # 4. Configure Metrics
    meter_provider = MeterProvider(resource=resource)
    try:
        metrics.set_meter_provider(meter_provider)
    except Exception:
        pass
    _METER_PROVIDER = meter_provider

    meter = meter_provider.get_meter(service_name)
    _TOKEN_COUNTER = meter.create_counter(
        name="yani_engine_llm_tokens_total",
        unit="tokens",
        description="Total tokens consumed by LLM interactions",
    )
    _LLM_LATENCY_HISTOGRAM = meter.create_histogram(
        name="yani_engine_llm_latency_seconds",
        unit="s",
        description="LLM request/response round-trip latency in seconds",
    )
    _MCP_DURATION_HISTOGRAM = meter.create_histogram(
        name="yani_engine_mcp_tool_duration_seconds",
        unit="s",
        description="MCP tool execution latency in seconds",
    )
    _CIRCUIT_BREAKER_COUNTER = meter.create_counter(
        name="yani_engine_circuit_breaker_events_total",
        unit="events",
        description="Total count of circuit breaker status transitions",
    )
    _CONSENSUS_DISAGREEMENT_COUNTER = meter.create_counter(
        name="yani.consensus_disagreement_total",
        unit="1",
        description="Symmetric difference count between AST and LSP blast-radius symbol sets",
    )
    _PLANE_T_INPUT_COUNTER = meter.create_counter(
        name="yani.tokens.input",
        unit="tokens",
        description="Uncached input tokens per wave",
    )
    _PLANE_T_OUTPUT_COUNTER = meter.create_counter(
        name="yani.tokens.output",
        unit="tokens",
        description="Output tokens per wave",
    )
    _PLANE_T_CACHE_READ_COUNTER = meter.create_counter(
        name="yani.tokens.cache_read",
        unit="tokens",
        description="Prompt-cache read tokens per wave",
    )
    _PLANE_T_CACHE_WRITE_COUNTER = meter.create_counter(
        name="yani.tokens.cache_write",
        unit="tokens",
        description="Prompt-cache write tokens per wave",
    )
    _PLANE_T_SCHEMA_HISTOGRAM = meter.create_histogram(
        name="yani.tokens.schema_per_turn",
        unit="tokens",
        description="Tool schema tokens per turn",
    )
    _PLANE_T_CACHE_HIT_RATIO_HISTOGRAM = meter.create_histogram(
        name="yani.cache.hit_ratio",
        unit="1",
        description="Prompt cache hit ratio cache_read / max(input + cache_read, 1)",
    )

    _IS_INITIALIZED = True
    get_logger().info("OpenTelemetry initialized", service_name=service_name, endpoint=otlp_endpoint)


def shutdown_telemetry() -> None:
    """Flushes and shuts down active TracerProvider and MeterProvider."""
    global _TRACER_PROVIDER, _METER_PROVIDER, _IS_INITIALIZED
    global _TOKEN_COUNTER, _LLM_LATENCY_HISTOGRAM, _MCP_DURATION_HISTOGRAM, _CIRCUIT_BREAKER_COUNTER
    global _CONSENSUS_DISAGREEMENT_TOTAL, _WAVE_TOKEN_METRICS
    global _PLANE_T_INPUT_COUNTER, _PLANE_T_OUTPUT_COUNTER, _PLANE_T_CACHE_READ_COUNTER
    global _PLANE_T_CACHE_WRITE_COUNTER, _PLANE_T_SCHEMA_HISTOGRAM, _PLANE_T_CACHE_HIT_RATIO_HISTOGRAM
    if _TRACER_PROVIDER is not None:
        try:
            _TRACER_PROVIDER.shutdown()
        except Exception:
            pass
        _TRACER_PROVIDER = None

    if _METER_PROVIDER is not None:
        try:
            _METER_PROVIDER.shutdown()
        except Exception:
            pass
        _METER_PROVIDER = None

    _TOKEN_COUNTER = None
    _LLM_LATENCY_HISTOGRAM = None
    _MCP_DURATION_HISTOGRAM = None
    _CIRCUIT_BREAKER_COUNTER = None
    _CONSENSUS_DISAGREEMENT_TOTAL = 0
    _PLANE_T_INPUT_COUNTER = None
    _PLANE_T_OUTPUT_COUNTER = None
    _PLANE_T_CACHE_READ_COUNTER = None
    _PLANE_T_CACHE_WRITE_COUNTER = None
    _PLANE_T_SCHEMA_HISTOGRAM = None
    _PLANE_T_CACHE_HIT_RATIO_HISTOGRAM = None
    _WAVE_TOKEN_METRICS = {}
    _IS_INITIALIZED = False


def get_tracer(name: str = "yani-engine") -> trace.Tracer:
    """Returns an OpenTelemetry tracer for span instrumentation."""
    if _TRACER_PROVIDER is not None:
        return _TRACER_PROVIDER.get_tracer(name)
    return trace.get_tracer(name)


@asynccontextmanager
async def trace_span(name: str, attributes: Optional[Dict[str, Any]] = None):
    """
    Async context manager that creates a child span with automatic timing and exception capture.
    """
    tracer = get_tracer()
    with tracer.start_as_current_span(name) as span:
        if attributes and span.is_recording():
            for k, v in attributes.items():
                if v is not None:
                    span.set_attribute(k, str(v) if not isinstance(v, (bool, int, float, str)) else v)
        try:
            yield span
            if span.is_recording():
                span.set_status(Status(StatusCode.OK))
        except Exception as exc:
            if span.is_recording():
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)))
            raise


def trace_async_step(span_name: str, attributes_extractor: Optional[Callable[..., Dict[str, Any]]] = None):
    """
    Decorator for async methods/functions to create an active OpenTelemetry span.
    """
    def decorator(func: Callable):
        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            attrs = {}
            if attributes_extractor:
                try:
                    attrs = attributes_extractor(*args, **kwargs)
                except Exception:
                    pass
            async with trace_span(span_name, attrs):
                return await func(*args, **kwargs)
        return wrapper
    return decorator


def record_token_metric(model: str, prompt_tokens: int = 0, candidate_tokens: int = 0, total_tokens: int = 0) -> None:
    """Records LLM token consumption metrics across prompt, candidate, and total dimensions."""
    if _TOKEN_COUNTER is not None:
        if prompt_tokens > 0:
            _TOKEN_COUNTER.add(prompt_tokens, {"model": model, "token_type": "prompt"})
        if candidate_tokens > 0:
            _TOKEN_COUNTER.add(candidate_tokens, {"model": model, "token_type": "candidate"})
        if total_tokens > 0:
            _TOKEN_COUNTER.add(total_tokens, {"model": model, "token_type": "total"})


def record_llm_latency(model: str, latency_seconds: float, status: str = "success") -> None:
    """Records LLM round-trip execution latency."""
    if _LLM_LATENCY_HISTOGRAM is not None:
        _LLM_LATENCY_HISTOGRAM.record(latency_seconds, {"model": model, "status": status})


def record_mcp_duration(server: str, tool: str, duration_seconds: float, status: str = "success") -> None:
    """Records MCP RPC tool execution latency."""
    if _MCP_DURATION_HISTOGRAM is not None:
        _MCP_DURATION_HISTOGRAM.record(duration_seconds, {"server": server, "tool": tool, "status": status})


def record_circuit_breaker_event(server: str, event_type: str, reason: Optional[str] = None) -> None:
    """Records circuit breaker status transition events."""
    if _CIRCUIT_BREAKER_COUNTER is not None:
        attrs = {"server": server, "event": event_type}
        if reason:
            attrs["reason"] = str(reason)[:100]
        _CIRCUIT_BREAKER_COUNTER.add(1, attrs)


def record_consensus_disagreement(count: int) -> int:
    """Increment yani.consensus_disagreement_total by |AST ^ LSP|."""
    global _CONSENSUS_DISAGREEMENT_TOTAL
    if count > 0:
        _CONSENSUS_DISAGREEMENT_TOTAL += count
        if _CONSENSUS_DISAGREEMENT_COUNTER is not None:
            _CONSENSUS_DISAGREEMENT_COUNTER.add(count)
    return _CONSENSUS_DISAGREEMENT_TOTAL


def get_consensus_disagreement_total() -> int:
    return _CONSENSUS_DISAGREEMENT_TOTAL


def record_wave_token_metrics(
    wave_id: str,
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    schema_tokens: int = 0,
    evidence_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Record Plane-T token/cache metrics per wave with zero-division safe hit_ratio."""
    wave_key = wave_id if isinstance(wave_id, str) and wave_id.strip() else "session"
    bucket = _WAVE_TOKEN_METRICS.setdefault(
        wave_key,
        {
            "input": 0,
            "output": 0,
            "cache_read": 0,
            "cache_write": 0,
            "schema_per_turn": 0,
            "hit_ratio": 0.0,
        },
    )
    in_tok = max(int(input_tokens), 0)
    out_tok = max(int(output_tokens), 0)
    cr_tok = max(int(cache_read_tokens), 0)
    cw_tok = max(int(cache_write_tokens), 0)
    sch_tok = max(int(schema_tokens), 0)

    bucket["input"] += in_tok
    bucket["output"] += out_tok
    bucket["cache_read"] += cr_tok
    bucket["cache_write"] += cw_tok
    bucket["schema_per_turn"] = sch_tok if sch_tok > 0 else bucket["schema_per_turn"]
    bucket["hit_ratio"] = bucket["cache_read"] / max(bucket["input"] + bucket["cache_read"], 1)

    attrs = {"wave.id": wave_key}
    if _PLANE_T_INPUT_COUNTER is not None and in_tok > 0:
        _PLANE_T_INPUT_COUNTER.add(in_tok, attrs)
    if _PLANE_T_OUTPUT_COUNTER is not None and out_tok > 0:
        _PLANE_T_OUTPUT_COUNTER.add(out_tok, attrs)
    if _PLANE_T_CACHE_READ_COUNTER is not None and cr_tok > 0:
        _PLANE_T_CACHE_READ_COUNTER.add(cr_tok, attrs)
    if _PLANE_T_CACHE_WRITE_COUNTER is not None and cw_tok > 0:
        _PLANE_T_CACHE_WRITE_COUNTER.add(cw_tok, attrs)
    if _PLANE_T_SCHEMA_HISTOGRAM is not None and sch_tok > 0:
        _PLANE_T_SCHEMA_HISTOGRAM.record(sch_tok, attrs)
    if _PLANE_T_CACHE_HIT_RATIO_HISTOGRAM is not None and (in_tok + cr_tok) > 0:
        _PLANE_T_CACHE_HIT_RATIO_HISTOGRAM.record(bucket["hit_ratio"], attrs)

    active_journal = _ACTIVE_JOURNAL_VAR.get()
    active_sid = _ACTIVE_JOURNAL_SESSION_VAR.get()
    if active_journal is not None and active_sid:
        try:
            active_journal.enqueue_event(
                active_sid,
                "wave_token_metrics",
                {"wave_id": wave_key, **bucket},
                critical=False,
            )
        except Exception:
            pass

    target_ev_dir = evidence_dir or (
        Path.cwd() / ".yani" / "evidence" if (Path.cwd() / ".yani").is_dir() else None
    )
    if target_ev_dir is not None:
        try:
            target_ev_dir.mkdir(parents=True, exist_ok=True)
            metrics_file = target_ev_dir / "wave_token_metrics.json"
            metrics_file.write_text(json.dumps(_WAVE_TOKEN_METRICS, sort_keys=True), encoding="utf-8")
        except (OSError, TypeError):
            pass

    return dict(bucket)


def get_wave_token_metrics(*, evidence_dir: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    if _WAVE_TOKEN_METRICS:
        return {k: dict(v) for k, v in _WAVE_TOKEN_METRICS.items()}
    target_ev_dir = evidence_dir or (Path.cwd() / ".yani" / "evidence")
    metrics_file = target_ev_dir / "wave_token_metrics.json"
    if metrics_file.is_file():
        try:
            data = json.loads(metrics_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): dict(v) for k, v in data.items() if isinstance(v, dict)}
        except (OSError, json.JSONDecodeError):
            pass
    return {}
