from __future__ import annotations

import argparse
import calendar
import json
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from zoneinfo import ZoneInfo

import feedparser
import httpx
from bs4 import BeautifulSoup
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    OpenAI,
    OpenAIError,
)
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

# ---------------------------------------------------------------------------
# Caminhos e constantes da estrutura do repositório
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
ARCHIVE_DIR = DATA_DIR / "archive"
EXTRACTED_DIR = DATA_DIR / "extracted"
LATEST_PATH = DATA_DIR / "latest.json"
MANIFEST_PATH = DATA_DIR / "manifest.json"
SOURCES_CONFIG_PATH = ROOT / "config" / "sources.json"

SAO_PAULO_TZ = ZoneInfo("America/Sao_Paulo")
USER_AGENT = "GenAI-Briefing-Bot/1.0 (+https://github.com)"

# Configuração padrão de LLM e resiliência (sobrescrevível por variáveis de ambiente / CLI)
OPENAI_DEFAULT_BASE_URL = "https://api.openai.com/v1"
OPENAI_PRIMARY_DEFAULT_MODEL = "gpt-4o-mini"
GEMINI_DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
GEMINI_BACKUP_DEFAULT_MODEL = "gemini-4-hydrogen"
DEFAULT_LLM_BATCH_SIZE = 4
DEFAULT_LLM_BATCH_DELAY_SECONDS = 15.0
DEFAULT_LLM_TIMEOUT_SECONDS = 90.0
DEFAULT_LLM_MAX_SUMMARY_CHARS = 600
DEFAULT_LLM_STREAM = False
MAX_CANDIDATES = 60

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
DEFAULT_MAX_PROVIDER_ATTEMPTS = 3
BACKOFF_SECONDS: tuple[float, ...] = (15.0, 30.0, 60.0)
TRANSPORT_RETRY_WAIT_SECONDS = 5.0
DAILY_QUOTA_MARKERS: tuple[str, ...] = (
    "perday",
    "per day",
    "daily",
    "insufficient_quota",
    "exceeded your current quota",
)

CategoryId = Literal[
    "artigos-estudos",
    "cyber-security",
    "noticias-de-mercado",
    "evolucao",
    "implantacao",
    "boas-praticas",
    "inovacao",
]

RegionId = Literal["Brasil", "EUA", "Europa", "China", "Global"]

CANONICAL_REGIONS: tuple[RegionId, ...] = (
    "Brasil",
    "EUA",
    "Europa",
    "China",
    "Global",
)

REGION_ORDER: dict[str, int] = {region: idx for idx, region in enumerate(CANONICAL_REGIONS)}

REGION_ALIASES: dict[str, RegionId] = {
    "brasil": "Brasil",
    "brazil": "Brasil",
    "br": "Brasil",
    "pt-br": "Brasil",
    "eua": "EUA",
    "us": "EUA",
    "usa": "EUA",
    "estados unidos": "EUA",
    "united states": "EUA",
    "américa do norte": "EUA",
    "america do norte": "EUA",
    "europa": "Europa",
    "europe": "Europa",
    "eu": "Europa",
    "ue": "Europa",
    "frança": "Europa",
    "franca": "Europa",
    "france": "Europa",
    "alemanha": "Europa",
    "germany": "Europa",
    "reino unido": "Europa",
    "uk": "Europa",
    "china": "China",
    "cn": "China",
    "global": "Global",
    "worldwide": "Global",
    "internacional": "Global",
    "international": "Global",
    "multi-região": "Global",
    "multi-regiao": "Global",
}

CATEGORY_PREFIX: dict[CategoryId, str] = {
    "artigos-estudos": "ae",
    "cyber-security": "cyb",
    "noticias-de-mercado": "mkt",
    "evolucao": "evo",
    "implantacao": "imp",
    "boas-praticas": "bp",
    "inovacao": "ino",
}

DEFAULT_CATEGORIES: list[dict[str, Any]] = [
    {
        "id": "artigos-estudos",
        "order": 1,
        "label": "Artigos & Estudos",
        "subtitle": "Relatos de engenharia, papers e whitepapers",
    },
    {
        "id": "cyber-security",
        "order": 2,
        "label": "Cyber Security",
        "subtitle": "Segurança, privacidade e ameaças",
    },
    {
        "id": "noticias-de-mercado",
        "order": 3,
        "label": "Notícias de mercado",
        "subtitle": "Sinais econômicos, adoção e escala",
    },
    {
        "id": "evolucao",
        "order": 4,
        "label": "Evolução",
        "subtitle": "Modelos e capacidades",
    },
    {
        "id": "implantacao",
        "order": 5,
        "label": "Implantação",
        "subtitle": "Infraestrutura, IaC e runtimes",
    },
    {
        "id": "boas-praticas",
        "order": 6,
        "label": "Boas práticas",
        "subtitle": "Governança, segurança e FinOps",
    },
    {
        "id": "inovacao",
        "order": 7,
        "label": "Inovação",
        "subtitle": "Fronteiras de arquitetura e produto",
    },
]

CATEGORY_ORDER: dict[str, int] = {cat["id"]: cat["order"] for cat in DEFAULT_CATEGORIES}

# Termos usados para filtrar feeds gerais (principalmente portais brasileiros)
# com fronteira de palavra (\b) para evitar falsos positivos como "ia" em "dia".
AI_FILTER_KEYWORDS: list[str] = [
    "ia",
    "ai",
    "inteligência artificial",
    "inteligencia artificial",
    "ia generativa",
    "genai",
    "llm",
    "llms",
    "agente",
    "agentes",
    "agentic",
    "bedrock",
    "sagemaker",
    "vertex",
    "gemini",
    "openai",
    "anthropic",
    "claude",
    "deepseek",
    "mistral",
    "qwen",
    "llama",
    "sabiá",
    "sabia",
    "maritaca",
    "gpu",
    "gpus",
    "nvidia",
    "rag",
    "mcp",
    "fine-tuning",
    "machine learning",
    "aprendizado de máquina",
    "aprendizado de maquina",
    "deep learning",
    "transformer",
    "inferência",
    "inferencia",
    "token",
    "tokens",
    "modelo de linguagem",
    "modelos de linguagem",
    "data center",
    "datacenter",
    "pbia",
]

# Fontes padrão. Valide sempre com `--check-sources` ou sobrescreva em `config/sources.json`.
# Sugestão adicional para `config/sources.json` (verifique HTTPS/redirect antes de ativar):
# Agência FAPESP RSS: http://agencia.fapesp.br/rss/
DEFAULT_SOURCES: list[dict[str, Any]] = [
    {
        "name": "arXiv (cs.AI, cs.CL, cs.LG)",
        "region": "Global",
        "url": (
            "https://export.arxiv.org/api/query?"
            "search_query=cat:cs.AI+OR+cat:cs.CL+OR+cat:cs.LG"
            "&sortBy=submittedDate&sortOrder=descending&max_results=30"
        ),
        "kind": "arxiv",
    },
    {
        "name": "Hugging Face Blog",
        "region": "EUA / Global",
        "url": "https://huggingface.co/blog/feed.xml",
        "kind": "rss",
    },
    {
        "name": "AWS Machine Learning Blog",
        "region": "EUA",
        "url": "https://aws.amazon.com/blogs/machine-learning/feed/",
        "kind": "rss",
    },
    {
        "name": "Google Research Blog",
        "region": "EUA",
        "url": "https://research.google/blog/rss/",
        "kind": "rss",
    },
    {
        "name": "OpenAI News",
        "region": "EUA",
        "url": "https://openai.com/news/rss.xml",
        "kind": "rss",
    },
    {
        "name": "AWS Brasil Blog",
        "region": "Brasil",
        "url": "https://aws.amazon.com/pt/blogs/aws-brasil/feed/",
        "kind": "rss",
        "keywords": AI_FILTER_KEYWORDS,
    },
    {
        "name": "Google Brasil Blog",
        "region": "Brasil",
        "url": "https://blog.google/intl/pt-br/feed/",
        "kind": "rss",
        "keywords": AI_FILTER_KEYWORDS,
    },
    {
        "name": "Teletime",
        "region": "Brasil",
        "url": "https://teletime.com.br/feed/",
        "kind": "rss",
        "keywords": AI_FILTER_KEYWORDS,
    },
    {
        "name": "Mobile Time",
        "region": "Brasil",
        "url": "https://www.mobiletime.com.br/feed/",
        "kind": "rss",
        "keywords": AI_FILTER_KEYWORDS,
    },
]

TRACKING_PARAMS = {"fbclid", "gclid", "mc_cid", "mc_eid", "ref"}
REGION_SPLIT_RE = re.compile(r"\s*(?:/|,|;|\+|\||&|\be\b|\band\b)\s*", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Logging sem buffer (mantém [info] e [aviso] em ordem real no GitHub Actions)
# ---------------------------------------------------------------------------


def log_info(message: str) -> None:
    print(message, flush=True)


def log_warn(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# Helpers de ambiente e provedores LLM (primário OpenAI + backup Gemini isolados)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LLMProvider:
    name: str
    api_key: str
    model: str
    base_url: str | None = None


def _clean_env(name: str) -> str:
    return (os.getenv(name) or "").strip().strip("\"'")


def _get_positive_int_env(name: str, default: int) -> int:
    raw = _clean_env(name)
    if not raw:
        return default
    try:
        value = int(raw)
        if value > 0:
            return value
    except ValueError:
        pass
    log_warn(f"[aviso] Variável {name}={raw!r} inválida; usando padrão {default}.")
    return default


def _get_non_negative_float_env(name: str, default: float) -> float:
    raw = _clean_env(name)
    if not raw:
        return default
    try:
        value = float(raw)
        if value >= 0:
            return value
    except ValueError:
        pass
    log_warn(f"[aviso] Variável {name}={raw!r} inválida; usando padrão {default}.")
    return default


def _get_positive_float_env(name: str, default: float) -> float:
    raw = _clean_env(name)
    if not raw:
        return default
    try:
        value = float(raw)
        if value > 0:
            return value
    except ValueError:
        pass
    log_warn(f"[aviso] Variável {name}={raw!r} inválida; usando padrão {default}.")
    return default


def _get_bool_env(name: str, default: bool) -> bool:
    raw = _clean_env(name).lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "sim", "on"}:
        return True
    if raw in {"0", "false", "no", "nao", "não", "off"}:
        return False
    log_warn(f"[aviso] Variável {name}={raw!r} inválida; usando padrão {default}.")
    return default


def _provider_fingerprint(provider: LLMProvider) -> tuple[str, str, str]:
    endpoint = (provider.base_url or OPENAI_DEFAULT_BASE_URL).rstrip("/").lower()
    return (provider.api_key, endpoint, provider.model)


def _is_likely_openai_key(api_key: str) -> bool:
    return api_key.startswith("sk-") and not api_key.startswith(("sk-or-", "sk-ant-"))


def _build_llm_providers() -> list[LLMProvider]:
    providers: list[LLMProvider] = []
    seen: set[tuple[str, str, str]] = set()

    # 1) Provedor primário: OpenAI (estritamente isolado em OPENAI_*)
    openai_key = _clean_env("OPENAI_API_KEY")
    openai_base_url = _clean_env("OPENAI_BASE_URL") or _clean_env("OPENAI_API_BASE") or None
    openai_model = _clean_env("OPENAI_MODEL") or OPENAI_PRIMARY_DEFAULT_MODEL

    if openai_key:
        if not openai_base_url and not _is_likely_openai_key(openai_key):
            log_warn(
                "[aviso] OPENAI_API_KEY não parece ser da OpenAI e OPENAI_BASE_URL está vazio — "
                "pulando primário para não enviar a chave errada a api.openai.com."
            )
        elif not openai_base_url and "/" in openai_model:
            log_warn(
                f"[aviso] OPENAI_MODEL={openai_model!r} contém '/' (formato de roteador/OpenRouter), "
                "mas OPENAI_BASE_URL está vazio — pulando primário para evitar HTTP 400 "
                "(invalid model ID) em api.openai.com."
            )
        else:
            primary = LLMProvider(
                name="openai-primary",
                api_key=openai_key,
                model=openai_model,
                base_url=openai_base_url,
            )
            providers.append(primary)
            seen.add(_provider_fingerprint(primary))

    # 2) Provedor secundário (backup): Gemini (GEMINI_*, com fallback legado para LLM_*)
    gemini_key = _clean_env("GEMINI_API_KEY")
    if gemini_key:
        gemini_base_url = _clean_env("GEMINI_BASE_URL") or GEMINI_DEFAULT_BASE_URL
        gemini_model = _clean_env("GEMINI_MODEL") or GEMINI_BACKUP_DEFAULT_MODEL
        backup = LLMProvider(
            name="gemini-backup",
            api_key=gemini_key,
            model=gemini_model,
            base_url=gemini_base_url,
        )
        if _provider_fingerprint(backup) not in seen:
            providers.append(backup)
            seen.add(_provider_fingerprint(backup))
    else:
        llm_key = _clean_env("LLM_API_KEY")
        llm_base_url = _clean_env("LLM_BASE_URL") or None
        llm_model = _clean_env("LLM_MODEL") or None

        if llm_key:
            if not llm_model:
                log_warn(
                    "[aviso] LLM_API_KEY definida, mas LLM_MODEL está vazio — pulando secundário."
                )
            elif not llm_base_url and not _is_likely_openai_key(llm_key):
                log_warn(
                    "[aviso] LLM_API_KEY não parece ser da OpenAI e LLM_BASE_URL está vazio — "
                    "pulando secundário para não enviar a chave errada a api.openai.com."
                )
            else:
                backup = LLMProvider(
                    name="gemini-backup",
                    api_key=llm_key,
                    model=llm_model,
                    base_url=llm_base_url,
                )
                if _provider_fingerprint(backup) not in seen:
                    providers.append(backup)
                    seen.add(_provider_fingerprint(backup))

    return providers


def _parse_retry_after(exc: APIStatusError, default_wait: float) -> float:
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None)
    if headers:
        raw = headers.get("retry-after")
        if raw:
            try:
                return max(1.0, min(float(raw), 90.0))
            except ValueError:
                pass
    return default_wait


def _is_daily_quota_error(exc: APIStatusError, body: Any) -> bool:
    if exc.status_code != 429:
        return False
    text = f"{exc} {body}".lower()
    return any(marker in text for marker in DAILY_QUOTA_MARKERS)


# ---------------------------------------------------------------------------
# Normalização de regiões (suporta simples e compostas + destaque Brasil)
# ---------------------------------------------------------------------------


def parse_regions(raw_region: str | None, fallback: str = "Global") -> list[RegionId]:
    """Converte strings simples ou compostas (ex.: 'Europa / EUA') em regiões canônicas."""
    found: set[RegionId] = set()
    if raw_region:
        cleaned = re.sub(r"[()]", " / ", raw_region)
        for token in REGION_SPLIT_RE.split(cleaned):
            norm = token.strip().lower()
            if not norm:
                continue
            canonical = REGION_ALIASES.get(norm)
            if canonical:
                found.add(canonical)

    if not found and fallback and fallback != raw_region:
        return parse_regions(fallback, fallback="Global")
    if not found:
        return ["Global"]

    return sorted(found, key=lambda r: REGION_ORDER[r])


def format_region_label(regions: list[RegionId]) -> str:
    return " / ".join(regions)


def sort_regions(regions: list[RegionId]) -> list[RegionId]:
    return sorted(set(regions), key=lambda r: REGION_ORDER[r])


def compile_keyword_regex(keywords: list[str] | None) -> re.Pattern[str] | None:
    if not keywords:
        return None
    escaped = [re.escape(k.strip()) for k in keywords if k and k.strip()]
    if not escaped:
        return None
    return re.compile(r"\b(?:" + "|".join(escaped) + r")\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Modelos Pydantic (contrato de data/latest.json e data/manifest.json)
# ---------------------------------------------------------------------------


class SecondaryLink(BaseModel):
    label: str
    url: str


class BriefingItem(BaseModel):
    id: str
    category: CategoryId
    title: str
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    date_label: str
    region: str = "Global"
    regions: list[RegionId] = Field(default_factory=list)
    is_brazil: bool = False
    source: str
    summary: str
    url: str
    secondary_links: list[SecondaryLink] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def normalize_region_fields(self) -> BriefingItem:
        raw = " / ".join(self.regions) if self.regions else self.region
        normalized = parse_regions(raw, fallback="Global")
        self.regions = normalized
        self.region = format_region_label(normalized)
        self.is_brazil = "Brasil" in normalized
        return self


class CategoryDef(BaseModel):
    id: CategoryId
    order: int
    label: str
    subtitle: str


class EditionMeta(BaseModel):
    edition_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    edition_label: str
    audience: str = "Arquiteto de Sistemas especialista em IA"
    language: str = "pt-BR"
    coverage: list[RegionId] = Field(default_factory=lambda: list(CANONICAL_REGIONS))
    active_regions: list[RegionId] = Field(default_factory=list)
    brazil_count: int = 0
    note: str
    total_items: int

    @model_validator(mode="after")
    def normalize_coverage(self) -> EditionMeta:
        parsed_coverage: set[RegionId] = set()
        for value in self.coverage:
            parsed_coverage.update(parse_regions(value, fallback="Global"))
        parsed_coverage.update(CANONICAL_REGIONS)
        self.coverage = sort_regions(list(parsed_coverage))

        if self.active_regions:
            parsed_active: set[RegionId] = set()
            for value in self.active_regions:
                parsed_active.update(parse_regions(value, fallback="Global"))
            self.active_regions = sort_regions(list(parsed_active))
        return self


class BriefingEdition(BaseModel):
    meta: EditionMeta
    categories: list[CategoryDef]
    radar: dict[str, Any] = Field(default_factory=dict)
    items: list[BriefingItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def sync_region_stats(self) -> BriefingEdition:
        active: set[RegionId] = set()
        for item in self.items:
            active.update(item.regions)
        self.meta.active_regions = sort_regions(list(active))
        self.meta.brazil_count = sum(1 for item in self.items if item.is_brazil)
        self.meta.total_items = len(self.items)
        return self


class ManifestEntry(BaseModel):
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    label: str
    path: str
    item_count: int
    brazil_count: int = 0
    is_inaugural: bool = False


class Manifest(BaseModel):
    latest: str
    editions: list[ManifestEntry]


# Contrato esperado na resposta estruturada do LLM
class LLMDroppedItem(BaseModel):
    id: str = ""
    url: str = ""
    reason: str = ""

    @field_validator("id", "url", "reason", mode="before")
    @classmethod
    def coerce_none_to_empty(cls, value: Any) -> str:
        return "" if value is None else str(value).strip()


class LLMBriefingItem(BaseModel):
    id: str | None = None
    category: CategoryId
    title: str
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    date_label: str
    region: str
    source: str
    summary: str
    url: str
    secondary_links: list[SecondaryLink] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)

    @field_validator("secondary_links", mode="before")
    @classmethod
    def normalize_secondary_links(cls, value: Any) -> list[Any]:
        if not isinstance(value, list):
            return []
        return [
            entry
            for entry in value
            if isinstance(entry, dict) and entry.get("label") and entry.get("url")
        ]

    @field_validator("tags", mode="before")
    @classmethod
    def normalize_tags(cls, value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        return [str(tag).strip() for tag in value if str(tag).strip()][:6]


class LLMSelection(BaseModel):
    items: list[LLMBriefingItem] = Field(default_factory=list)
    dropped: list[LLMDroppedItem] = Field(default_factory=list)

    @field_validator("items", "dropped", mode="before")
    @classmethod
    def coerce_null_list(cls, value: Any) -> list[Any]:
        return value if isinstance(value, list) else []


# Estrutura interna de item coletado
class RawEntry(BaseModel):
    source_name: str
    region: str
    title: str
    url: str
    published_at: datetime
    summary: str


# ---------------------------------------------------------------------------
# Utilitários de texto, URL e escrita atômica
# ---------------------------------------------------------------------------


def clean_html_text(raw: str, max_chars: int = 1200) -> str:
    if not raw:
        return ""
    text = BeautifulSoup(raw, "html.parser").get_text(" ", strip=True)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_chars]


def canonicalize_url(raw_url: str) -> str:
    url = raw_url.strip()
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()

    if scheme == "http" and netloc in {"arxiv.org", "www.arxiv.org"}:
        scheme = "https"

    query_items = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS
    ]
    path = parsed.path.rstrip("/") or "/"
    return urlunparse((scheme, netloc, path, "", urlencode(query_items), ""))


def is_valid_https_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "https" and bool(parsed.netloc)


def strip_json_fences(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    tmp_path.replace(path)


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    tmp_path.replace(path)


# ---------------------------------------------------------------------------
# MODO 1: Extração do index.html monolítico para a estrutura do repositório
# ---------------------------------------------------------------------------


def find_balanced_literal(source: str, start_idx: int) -> tuple[str, int] | None:
    """Extrai um literal JS {...} ou [...] balanceado sem usar eval()."""
    if start_idx >= len(source) or source[start_idx] not in "{[":
        return None

    open_ch = source[start_idx]
    close_ch = "}" if open_ch == "{" else "]"
    depth = 0
    i = start_idx
    n = len(source)

    in_single = False
    in_double = False
    in_template = False
    in_line_comment = False
    in_block_comment = False

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_single:
            if ch == "\\":
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if in_template:
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                in_template = False
            i += 1
            continue

        if ch == "/" and nxt == "/":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        if ch == "`":
            in_template = True
            i += 1
            continue

        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return source[start_idx : i + 1], i + 1
        i += 1

    return None


def update_manifest(edition: BriefingEdition, is_inaugural: bool = False) -> None:
    editions: list[ManifestEntry] = []
    if MANIFEST_PATH.exists():
        try:
            existing = Manifest.model_validate_json(MANIFEST_PATH.read_text(encoding="utf-8"))
            editions = [
                e for e in existing.editions if e.date != edition.meta.edition_date
            ]
        except (ValidationError, json.JSONDecodeError) as exc:
            log_warn(f"[aviso] manifest.json inválido, recriando ({exc})")

    editions.append(
        ManifestEntry(
            date=edition.meta.edition_date,
            label=edition.meta.edition_label,
            path=f"./data/archive/{edition.meta.edition_date}.json",
            item_count=edition.meta.total_items,
            brazil_count=edition.meta.brazil_count,
            is_inaugural=is_inaugural,
        )
    )
    editions.sort(key=lambda e: e.date, reverse=True)
    manifest = Manifest(latest=editions[0].date, editions=editions)
    write_json(MANIFEST_PATH, manifest.model_dump())


def save_edition(edition: BriefingEdition, is_inaugural: bool = False) -> None:
    archive_path = ARCHIVE_DIR / f"{edition.meta.edition_date}.json"
    payload = edition.model_dump()
    write_json(archive_path, payload)
    write_json(LATEST_PATH, payload)
    update_manifest(edition, is_inaugural=is_inaugural)


def extract_from_html(html_path: Path, in_place: bool = False) -> int:
    if not html_path.exists():
        log_warn(f"[erro] Arquivo não encontrado: {html_path}")
        return 1

    raw_html = html_path.read_text(encoding="utf-8")
    soup = BeautifulSoup(raw_html, "html.parser")
    head = soup.head or soup.new_tag("head")
    if soup.head is None and soup.html is not None:
        soup.html.insert(0, head)

    style_tags = soup.find_all("style")
    css_chunks = [tag.get_text() for tag in style_tags if tag.get_text().strip()]
    if css_chunks:
        styles_content = "\n\n".join(chunk.strip() for chunk in css_chunks) + "\n"
        write_text(ROOT / "styles.css", styles_content)
        log_info(f"[ok] styles.css escrito ({len(styles_content)} caracteres).")
        for tag in style_tags:
            tag.decompose()
        head.append(soup.new_tag("link", rel="stylesheet", href="./styles.css"))

    inline_scripts = [s for s in soup.find_all("script") if not s.get("src")]
    js_chunks: list[str] = []
    structured_found = False
    decl_pattern = re.compile(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*")

    for idx, script in enumerate(inline_scripts, start=1):
        script_type = (script.get("type") or "").strip().lower()
        body = script.get_text().strip()
        if not body:
            script.decompose()
            continue

        if script_type == "application/json":
            try:
                parsed = json.loads(body)
                if isinstance(parsed, dict) and {"meta", "items"}.issubset(parsed.keys()):
                    edition = BriefingEdition.model_validate(parsed)
                    save_edition(edition, is_inaugural=True)
                    structured_found = True
                    log_info(
                        f"[ok] Edição normalizada em data/archive/"
                        f"{edition.meta.edition_date}.json (Brasil: {edition.meta.brazil_count})."
                    )
                else:
                    out = EXTRACTED_DIR / f"inline_json_{idx}.json"
                    write_json(out, parsed)
                    log_info(f"[ok] JSON inline salvo em {out.relative_to(ROOT)}.")
            except (json.JSONDecodeError, ValidationError) as exc:
                out = EXTRACTED_DIR / f"inline_json_{idx}.raw.txt"
                write_text(out, body + "\n")
                log_warn(f"[aviso] Falha ao validar JSON inline ({exc}); salvo em {out}.")
            script.decompose()
            continue

        js_chunks.append(body)
        for match in decl_pattern.finditer(body):
            var_name = match.group(1)
            balanced = find_balanced_literal(body, match.end())
            if not balanced:
                continue
            literal, _ = balanced
            if len(literal) < 120:
                continue
            try:
                parsed_var = json.loads(literal)
            except json.JSONDecodeError:
                out_js = EXTRACTED_DIR / f"{var_name}.js"
                write_text(out_js, f"export const {var_name} = {literal};\n")
                continue

            if isinstance(parsed_var, dict) and {"meta", "items"}.issubset(parsed_var.keys()):
                try:
                    edition = BriefingEdition.model_validate(parsed_var)
                    save_edition(edition, is_inaugural=True)
                    structured_found = True
                    continue
                except ValidationError:
                    pass

            write_json(EXTRACTED_DIR / f"{var_name}.json", parsed_var)

        script.decompose()

    if js_chunks:
        write_text(ROOT / "app.js", "\n\n".join(js_chunks) + "\n")
        (soup.body or soup).append(soup.new_tag("script", src="./app.js", defer=""))

    target_html = html_path if in_place else html_path.with_name("index.refactored.html")
    if in_place:
        shutil.copy2(html_path, html_path.with_suffix(".html.bak"))
    write_text(target_html, str(soup))
    log_info(f"[ok] HTML refatorado salvo em {target_html.relative_to(ROOT)}.")

    if not structured_found:
        log_info(
            "[info] Nenhum objeto no schema BriefingEdition foi detectado automaticamente. "
            "Confira data/extracted/ se os dados estavam em sintaxe JS."
        )
    return 0


# ---------------------------------------------------------------------------
# MODO 2: Coleta, validação e geração diária via LLM
# ---------------------------------------------------------------------------


def load_sources() -> list[dict[str, Any]]:
    if SOURCES_CONFIG_PATH.exists():
        data = json.loads(SOURCES_CONFIG_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise ValueError("config/sources.json deve conter uma lista de objetos.")
        return data
    return DEFAULT_SOURCES


def parse_entry_datetime(entry: Any) -> datetime | None:
    struct = getattr(entry, "published_parsed", None) or getattr(entry, "updated_parsed", None)
    if struct is None:
        return None
    return datetime.fromtimestamp(calendar.timegm(struct), tz=timezone.utc)


def check_sources() -> int:
    sources = load_sources()
    ok_count = 0
    with httpx.Client(
        timeout=15.0,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    ) as client:
        for src in sources:
            name = src["name"]
            url = src["url"]
            regions = format_region_label(parse_regions(src.get("region"), fallback="Global"))
            try:
                resp = client.get(url)
                parsed = feedparser.parse(resp.content)
                count = len(parsed.entries)
                status = "OK" if resp.status_code == 200 and count > 0 else "ATENÇÃO"
                if status == "OK":
                    ok_count += 1
                log_info(
                    f"[{status}] [{regions}] {name}: HTTP {resp.status_code}, "
                    f"{count} entradas — {url}"
                )
            except httpx.HTTPError as exc:
                log_info(f"[ERRO] [{regions}] {name}: {exc} — {url}")

    log_info(f"\nResumo: {ok_count}/{len(sources)} fontes retornaram entradas válidas.")
    return 0 if ok_count == len(sources) else 2


def fetch_recent_entries(lookback_hours: int) -> list[RawEntry]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    sources = load_sources()
    seen_urls: set[str] = set()
    entries: list[RawEntry] = []

    if LATEST_PATH.exists():
        try:
            prev = BriefingEdition.model_validate_json(LATEST_PATH.read_text(encoding="utf-8"))
            seen_urls.update(canonicalize_url(item.url) for item in prev.items)
        except (ValidationError, json.JSONDecodeError):
            pass

    with httpx.Client(
        timeout=20.0,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    ) as client:
        for src in sources:
            name = src["name"]
            region = format_region_label(parse_regions(src.get("region"), fallback="Global"))
            feed_url = src["url"]
            keyword_re = compile_keyword_regex(src.get("keywords"))
            try:
                resp = client.get(feed_url)
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                log_warn(f"[aviso] Falha ao coletar '{name}': {exc}")
                continue

            parsed = feedparser.parse(resp.content)
            for item in parsed.entries:
                published = parse_entry_datetime(item)
                if published is None or published < cutoff:
                    continue

                raw_link = getattr(item, "link", "") or getattr(item, "id", "")
                if not raw_link:
                    continue

                url = canonicalize_url(raw_link)
                if not is_valid_https_url(url) or url in seen_urls:
                    continue

                title = clean_html_text(getattr(item, "title", ""), max_chars=240)
                if not title:
                    continue

                summary = clean_html_text(
                    getattr(item, "summary", "") or getattr(item, "description", ""),
                    max_chars=1200,
                )

                # Filtra feeds generalistas (ex.: portais BR) por aderência a IA/GenAI
                if keyword_re and not keyword_re.search(f"{title} {summary}"):
                    continue

                seen_urls.add(url)
                entries.append(
                    RawEntry(
                        source_name=name,
                        region=region,
                        title=title,
                        url=url,
                        published_at=published,
                        summary=summary,
                    )
                )

    # Prioriza itens do Brasil primeiro para não serem cortados pelo limite do prompt
    entries.sort(
        key=lambda e: (
            "Brasil" not in parse_regions(e.region, fallback="Global"),
            -e.published_at.timestamp(),
        )
    )
    return entries


def _invoke_chat_completion(
    client: OpenAI,
    model: str,
    system_prompt: str,
    user_prompt: str,
    use_stream: bool,
) -> tuple[str, str | None]:
    kwargs: dict[str, Any] = {
        "model": model,
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }

    if not use_stream:
        response = client.chat.completions.create(**kwargs)
        choice = response.choices[0]
        finish_reason = getattr(choice, "finish_reason", None)
        content = strip_json_fences(choice.message.content or "")
        return content, finish_reason

    stream = client.chat.completions.create(stream=True, **kwargs)
    chunks: list[str] = []
    finish_reason: str | None = None
    for chunk in stream:
        if not chunk.choices:
            continue
        first = chunk.choices[0]
        delta = getattr(first, "delta", None)
        if delta and getattr(delta, "content", None):
            chunks.append(delta.content)
        if getattr(first, "finish_reason", None):
            finish_reason = first.finish_reason

    return strip_json_fences("".join(chunks)), finish_reason


def call_llm_curate(
    entries: list[RawEntry],
    edition_date: str,
    lookback_hours: int = 24,
    batch_size: int | None = None,
    batch_delay: float | None = None,
    timeout_seconds: float | None = None,
    use_stream: bool | None = None,
    max_summary_chars: int | None = None,
) -> LLMSelection:
    providers = _build_llm_providers()
    if not providers:
        raise RuntimeError(
            "Nenhum provedor LLM válido configurado. "
            "Defina (OPENAI_API_KEY + OPENAI_MODEL opcional compatível com OPENAI_BASE_URL) "
            "e/ou (GEMINI_API_KEY + GEMINI_MODEL/GEMINI_BASE_URL opcionais) "
            "ou o legado (LLM_API_KEY + LLM_BASE_URL + LLM_MODEL)."
        )

    candidates = entries[:MAX_CANDIDATES]
    if not candidates:
        return LLMSelection(items=[], dropped=[])

    effective_batch_size = (
        batch_size
        if batch_size is not None and batch_size > 0
        else _get_positive_int_env("LLM_BATCH_SIZE", DEFAULT_LLM_BATCH_SIZE)
    )
    effective_batch_delay = (
        batch_delay
        if batch_delay is not None and batch_delay >= 0
        else _get_non_negative_float_env("LLM_BATCH_DELAY_SECONDS", DEFAULT_LLM_BATCH_DELAY_SECONDS)
    )
    effective_timeout = (
        float(timeout_seconds)
        if timeout_seconds is not None and timeout_seconds > 0
        else _get_positive_float_env("LLM_TIMEOUT_SECONDS", DEFAULT_LLM_TIMEOUT_SECONDS)
    )
    effective_stream = (
        use_stream
        if use_stream is not None
        else _get_bool_env("LLM_STREAM", DEFAULT_LLM_STREAM)
    )
    effective_summary_chars = (
        max_summary_chars
        if max_summary_chars is not None and max_summary_chars > 0
        else _get_positive_int_env("LLM_MAX_SUMMARY_CHARS", DEFAULT_LLM_MAX_SUMMARY_CHARS)
    )
    max_attempts = _get_positive_int_env("LLM_MAX_ATTEMPTS", DEFAULT_MAX_PROVIDER_ATTEMPTS)

    system_prompt = (
        "Você é editor técnico de um one-page diário sobre GenAI, LLMs e arquitetura de "
        "sistemas de IA voltado para um arquiteto de sistemas especialista em IA no Brasil.\n"
        "Meta de cobertura: processe TODOS os itens técnicos recebidos na entrada "
        "(relação 1:1). NÃO limite a um top-N e NÃO elimine itens para encurtar a edição.\n"
        "Regras estritas:\n"
        "1. Use EXCLUSIVAMENTE os itens fornecidos na entrada. Nunca invente fatos, números, "
        "datas ou URLs.\n"
        "2. Traduza títulos e resumos fielmente para português do Brasil, preservando siglas, "
        "nomenclaturas de modelos e termos técnicos no original (ex.: MoE, KV cache, RAG, LoRA, "
        "quantization, benchmarks, evals, Tool Calling, MCP).\n"
        "3. Resumo: escreva de 2 a 4 frases diretas focando no impacto arquitetural, operacional, "
        "de custo ou segurança. Se o texto de entrada for curto, escreva 1 a 2 frases fiéis ao "
        "que está explícito — NUNCA descarte um item técnico por ter pouco texto.\n"
        "4. Inclusão e descarte: inclua em `items` todo item relacionado a IA, GenAI, LLMs, agentes, "
        "MLOps, inferência, hardware, segurança de IA, regulação ou pesquisa. "
        "Só coloque em `dropped` se for duplicata exata ou claramente fora de tema "
        "(ex.: propaganda de evento sem anúncio técnico).\n"
        "5. Classifique cada item em UMA das 7 categorias exatas: "
        "'artigos-estudos', 'cyber-security', 'noticias-de-mercado', 'evolucao', 'implantacao', "
        "'boas-praticas', 'inovacao'. Se não houver item para uma categoria, apenas não a use.\n"
        "6. No campo `region`, use apenas estas regiões canônicas: "
        "'Brasil', 'EUA', 'Europa', 'China', 'Global'. Combine com ' / ' quando aplicável "
        "(ex.: 'Brasil / Global', 'EUA / Global'). Prioridade ao Brasil significa ORDENAR "
        "primeiro no array `items` — nunca descartar itens internacionais.\n"
        "7. Copie `url` EXATAMENTE como recebido na entrada (sem remover query string ou barra final). "
        "Se a entrada fornecer `id`, copie o mesmo `id`.\n"
        "8. Responda apenas com JSON válido (sem markdown nem texto extra):\n"
        '{"items": [{"id": "...", "category": "...", "title": "...", "date": "YYYY-MM-DD", '
        '"date_label": "DD/MM/YYYY", "region": "...", "source": "...", '
        '"summary": "...", "url": "https://...", "secondary_links": [], "tags": ["..."]}], '
        '"dropped": [{"id": "...", "url": "https://...", "reason": "..."}]}'
    )

    candidate_payload = [
        {
            "id": f"cand-{idx:02d}",
            "source": e.source_name,
            "region": e.region,
            "title": e.title,
            "url": e.url,
            "published_date": e.published_at.astimezone(SAO_PAULO_TZ).strftime("%Y-%m-%d"),
            "published_label": e.published_at.astimezone(SAO_PAULO_TZ).strftime("%d/%m/%Y"),
            "summary": e.summary[:effective_summary_chars],
        }
        for idx, e in enumerate(candidates, start=1)
    ]

    batches = [
        candidate_payload[i : i + effective_batch_size]
        for i in range(0, len(candidate_payload), effective_batch_size)
    ]
    total_batches = len(batches)

    log_info(
        f"[info] Curadoria LLM: {len(candidate_payload)} itens em {total_batches} lote(s) "
        f"(batch_size={effective_batch_size}, delay={effective_batch_delay:.0f}s, "
        f"timeout={effective_timeout:.0f}s, stream={effective_stream}, "
        f"max_summary={effective_summary_chars} chars, provedores={[p.name for p in providers]})"
    )

    clients: dict[str, OpenAI] = {}
    disabled_providers: set[str] = set()
    all_items: list[LLMBriefingItem] = []
    all_dropped: list[LLMDroppedItem] = []

    for batch_idx, batch_payload in enumerate(batches, start=1):
        user_prompt = (
            f"Data da edição: {edition_date}\n"
            f"Janela de coleta: últimas {lookback_hours}h\n"
            f"A entrada contém {len(batch_payload)} itens (lote {batch_idx}/{total_batches}). "
            f"Processe TODOS os {len(batch_payload)} itens: cada item deve sair em `items` OU em `dropped`.\n"
            "Itens coletados (allowlist oficial):\n"
            + json.dumps(batch_payload, ensure_ascii=False, indent=2)
        )

        active_providers = [p for p in providers if p.name not in disabled_providers]
        if not active_providers:
            raise RuntimeError(
                "Todos os provedores LLM foram desabilitados após erros de autenticação ou cota diária."
            )

        batch_result: LLMSelection | None = None
        last_error: Exception | None = None
        provider_errors: list[str] = []

        for p_idx, provider in enumerate(active_providers):
            endpoint = provider.base_url or OPENAI_DEFAULT_BASE_URL
            has_fallback = p_idx < len(active_providers) - 1
            log_info(
                f"[info] Lote {batch_idx}/{total_batches} ({len(batch_payload)} itens) | "
                f"LLM='{provider.name}' | endpoint={endpoint} | model={provider.model}"
            )

            client = clients.get(provider.name)
            if client is None:
                # timeout como float puro garante compatibilidade com httpx e httpx2
                client = OpenAI(
                    api_key=provider.api_key,
                    base_url=provider.base_url,
                    timeout=effective_timeout,
                    max_retries=0,
                )
                clients[provider.name] = client

            for attempt in range(1, max_attempts + 1):
                t0 = time.monotonic()
                try:
                    raw_content, finish_reason = _invoke_chat_completion(
                        client=client,
                        model=provider.model,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        use_stream=effective_stream,
                    )
                    elapsed = time.monotonic() - t0

                    if finish_reason == "length":
                        raise ValueError(
                            f"Resposta truncada (finish_reason=length) após {elapsed:.1f}s "
                            f"no lote {batch_idx}/{total_batches}."
                        )
                    if not raw_content:
                        raise ValueError(f"Resposta vazia do modelo após {elapsed:.1f}s.")

                    batch_result = LLMSelection.model_validate_json(raw_content)
                    log_info(
                        f"[info] Lote {batch_idx}/{total_batches} concluído via '{provider.name}' "
                        f"(tentativa {attempt}/{max_attempts}, tempo={elapsed:.1f}s): "
                        f"entrada={len(batch_payload)} | items={len(batch_result.items)} | "
                        f"dropped={len(batch_result.dropped)} | finish_reason={finish_reason}"
                    )
                    for dropped in batch_result.dropped:
                        log_info(
                            f"[info]   dropped id={dropped.id or '-'} "
                            f"url={dropped.url or '-'} | motivo={dropped.reason}"
                        )
                    break
                except AuthenticationError as exc:
                    elapsed = time.monotonic() - t0
                    last_error = exc
                    disabled_providers.add(provider.name)
                    provider_errors.append(
                        f"{provider.name}: AuthenticationError ({elapsed:.1f}s): {exc}"
                    )
                    log_warn(
                        f"[aviso] Falha de autenticação em '{provider.name}' "
                        f"({elapsed:.1f}s, desabilitado para os demais lotes): {exc}"
                    )
                    break
                except APIStatusError as exc:
                    elapsed = time.monotonic() - t0
                    last_error = exc
                    body = getattr(exc, "body", None)
                    daily_quota = _is_daily_quota_error(exc, body)
                    if daily_quota:
                        disabled_providers.add(provider.name)
                        provider_errors.append(
                            f"{provider.name}: HTTP {exc.status_code} cota diária ({elapsed:.1f}s): "
                            f"{body or exc}"
                        )
                        log_warn(
                            f"[aviso] Cota diária/saldo esgotado em '{provider.name}' "
                            f"({elapsed:.1f}s, desabilitado para os demais lotes): "
                            f"HTTP {exc.status_code}: {body or exc}"
                        )
                        break

                    if exc.status_code in RETRYABLE_STATUS_CODES and attempt < max_attempts:
                        default_wait = BACKOFF_SECONDS[min(attempt - 1, len(BACKOFF_SECONDS) - 1)]
                        wait_s = _parse_retry_after(exc, default_wait)
                        log_warn(
                            f"[aviso] '{provider.name}' retornou HTTP {exc.status_code} "
                            f"(tentativa {attempt}/{max_attempts}, {elapsed:.1f}s); "
                            f"aguardando {wait_s:.0f}s..."
                            + (f" | body={body}" if body else "")
                        )
                        time.sleep(wait_s)
                        continue

                    provider_errors.append(
                        f"{provider.name}: HTTP {exc.status_code} ({elapsed:.1f}s): {body or exc}"
                    )
                    log_warn(
                        f"[aviso] Falha no provedor '{provider.name}' "
                        f"(lote {batch_idx}/{total_batches}, {elapsed:.1f}s): "
                        f"HTTP {exc.status_code}: {exc}"
                        + (f" | body={body}" if body else "")
                    )
                    break
                except (APITimeoutError, APIConnectionError) as exc:
                    elapsed = time.monotonic() - t0
                    last_error = exc
                    # Sem backup disponível, faz 1 nova tentativa rápida antes de desistir
                    if not has_fallback and attempt < min(2, max_attempts):
                        log_warn(
                            f"[aviso] '{provider.name}' falhou ({type(exc).__name__}, "
                            f"tentativa {attempt}/{max_attempts}, {elapsed:.1f}s); "
                            f"aguardando {TRANSPORT_RETRY_WAIT_SECONDS:.0f}s..."
                        )
                        time.sleep(TRANSPORT_RETRY_WAIT_SECONDS)
                        continue

                    provider_errors.append(
                        f"{provider.name}: {type(exc).__name__} ({elapsed:.1f}s): {exc}"
                    )
                    log_warn(
                        f"[aviso] Falha no provedor '{provider.name}' "
                        f"(lote {batch_idx}/{total_batches}, {elapsed:.1f}s): "
                        f"{type(exc).__name__}: {exc}"
                    )
                    break
                except (OpenAIError, ValidationError, ValueError, IndexError) as exc:
                    elapsed = time.monotonic() - t0
                    last_error = exc
                    provider_errors.append(
                        f"{provider.name}: {type(exc).__name__} ({elapsed:.1f}s): {exc}"
                    )
                    log_warn(
                        f"[aviso] Falha no provedor '{provider.name}' "
                        f"(lote {batch_idx}/{total_batches}, {elapsed:.1f}s): "
                        f"{type(exc).__name__}: {exc}"
                    )
                    break

            if batch_result is not None:
                break

        if batch_result is None:
            details = " | ".join(provider_errors) or "nenhum erro registrado"
            raise RuntimeError(
                f"Todos os provedores LLM falharam no lote {batch_idx}/{total_batches}: {details}"
            ) from last_error

        all_items.extend(batch_result.items)
        all_dropped.extend(batch_result.dropped)

        if batch_idx < total_batches and effective_batch_delay > 0:
            log_info(
                f"[info] Aguardando {effective_batch_delay:.0f}s antes do próximo lote..."
            )
            time.sleep(effective_batch_delay)

    return LLMSelection(items=all_items, dropped=all_dropped)


def build_validated_edition(
    llm_result: LLMSelection,
    entries: list[RawEntry],
    edition_date: str,
    lookback_hours: int,
) -> BriefingEdition:
    allowlist: dict[str, RawEntry] = {canonicalize_url(e.url): e for e in entries}
    dedup_urls: set[str] = set()
    counters: dict[CategoryId, int] = {k: 0 for k in CATEGORY_PREFIX}
    prelim_items: list[tuple[CategoryId, bool, dict[str, Any]]] = []

    for item in llm_result.items:
        norm_url = canonicalize_url(item.url)
        if not is_valid_https_url(norm_url) or norm_url not in allowlist:
            log_warn(
                f"[guardrail] Descartado (URL fora da allowlist, id={item.id or '-'}): {item.url}"
            )
            continue
        if norm_url in dedup_urls:
            continue
        dedup_urls.add(norm_url)

        src_entry = allowlist[norm_url]
        # Combina a região atribuída pelo LLM com a região oficial da fonte quando for Brasil
        parsed_regions = parse_regions(item.region, fallback=src_entry.region)
        if "Brasil" in parse_regions(src_entry.region, fallback="Global"):
            parsed_regions = sort_regions([*parsed_regions, "Brasil"])

        valid_secondary = [
            SecondaryLink(label=link.label, url=canonicalize_url(link.url))
            for link in item.secondary_links
            if is_valid_https_url(canonicalize_url(link.url))
            and canonicalize_url(link.url) in allowlist
        ]

        is_brazil = "Brasil" in parsed_regions
        prelim_items.append(
            (
                item.category,
                is_brazil,
                {
                    "category": item.category,
                    "title": item.title.strip(),
                    "date": item.date,
                    "date_label": item.date_label.strip(),
                    "region": format_region_label(parsed_regions),
                    "regions": parsed_regions,
                    "is_brazil": is_brazil,
                    "source": item.source.strip() or src_entry.source_name,
                    "summary": item.summary.strip(),
                    "url": src_entry.url,
                    "secondary_links": valid_secondary,
                    "tags": [t.strip() for t in item.tags if t.strip()][:6],
                },
            )
        )

    # Dentro de cada categoria, itens do Brasil sempre aparecem primeiro
    prelim_items.sort(key=lambda row: (CATEGORY_ORDER[row[0]], not row[1]))

    final_items: list[BriefingItem] = []
    for category, _, payload in prelim_items:
        counters[category] += 1
        item_id = f"{CATEGORY_PREFIX[category]}-{counters[category]:02d}"
        final_items.append(BriefingItem(id=item_id, **payload))

    radar_data: dict[str, Any] = {}
    if LATEST_PATH.exists():
        try:
            prev = BriefingEdition.model_validate_json(LATEST_PATH.read_text(encoding="utf-8"))
            radar_data = prev.radar
        except (ValidationError, json.JSONDecodeError):
            pass

    formatted_date = datetime.strptime(edition_date, "%Y-%m-%d").strftime("%d/%m/%Y")
    brazil_total = sum(1 for item in final_items if item.is_brazil)

    return BriefingEdition(
        meta=EditionMeta(
            edition_date=edition_date,
            edition_label=f"Edição Diária — {formatted_date}",
            coverage=list(CANONICAL_REGIONS),
            note=(
                f"Curadoria automática com itens publicados nas últimas {lookback_hours}h "
                "e validados contra a allowlist de fontes oficiais "
                f"(Brasil, EUA, Europa, China e Global). Destaques do Brasil nesta edição: "
                f"{brazil_total}."
            ),
            total_items=len(final_items),
        ),
        categories=[CategoryDef.model_validate(c) for c in DEFAULT_CATEGORIES],
        radar=radar_data,
        items=final_items,
    )


def run_daily(
    lookback_hours: int,
    dry_run: bool,
    write_empty: bool,
    batch_size: int | None = None,
    batch_delay: float | None = None,
    timeout_seconds: float | None = None,
    use_stream: bool | None = None,
    max_summary_chars: int | None = None,
) -> int:
    now_brt = datetime.now(SAO_PAULO_TZ)
    edition_date = now_brt.strftime("%Y-%m-%d")

    entries = fetch_recent_entries(lookback_hours=lookback_hours)
    log_info(f"[info] {len(entries)} entradas novas coletadas (janela: {lookback_hours}h).")

    if not entries and not write_empty:
        log_info("[info] Sem novidades validadas na janela. Mantendo data/latest.json inalterado.")
        return 0

    llm_result = (
        call_llm_curate(
            entries=entries,
            edition_date=edition_date,
            lookback_hours=lookback_hours,
            batch_size=batch_size,
            batch_delay=batch_delay,
            timeout_seconds=timeout_seconds,
            use_stream=use_stream,
            max_summary_chars=max_summary_chars,
        )
        if entries
        else LLMSelection(items=[], dropped=[])
    )
    log_info(
        f"[info] Curadoria LLM consolidada: items={len(llm_result.items)} | "
        f"dropped={len(llm_result.dropped)}"
    )

    edition = build_validated_edition(
        llm_result=llm_result,
        entries=entries,
        edition_date=edition_date,
        lookback_hours=lookback_hours,
    )

    if edition.meta.total_items == 0 and not write_empty:
        log_info("[info] Nenhum item passou nos guardrails. Mantendo edição anterior.")
        return 0

    if dry_run:
        log_info(json.dumps(edition.model_dump(), ensure_ascii=False, indent=2))
        return 0

    save_edition(edition, is_inaugural=False)
    log_info(
        f"[ok] Edição {edition_date} gravada ({edition.meta.total_items} itens, "
        f"{edition.meta.brazil_count} do Brasil)."
    )
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extrai código do index.html e gera edições diárias validadas de GenAI."
    )
    parser.add_argument(
        "--extract-html",
        type=Path,
        help="Extrai <style>, <script> e blocos de dados do index.html para a estrutura.",
    )
    parser.add_argument(
        "--in-place",
        action="store_true",
        help="Com --extract-html, sobrescreve o HTML original (gerando backup .html.bak).",
    )
    parser.add_argument(
        "--check-sources",
        action="store_true",
        help="Testa conectividade HTTP e leitura RSS/Atom das fontes configuradas.",
    )
    parser.add_argument(
        "--lookback-hours",
        type=int,
        default=_get_positive_int_env("LOOKBACK_HOURS", 24),
        help="Janela retroativa de coleta em horas (padrão: 24).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=None,
        help=(
            "Itens por lote enviados ao LLM "
            f"(sobrescreve LLM_BATCH_SIZE; padrão: {DEFAULT_LLM_BATCH_SIZE})."
        ),
    )
    parser.add_argument(
        "--batch-delay",
        type=float,
        default=None,
        help=(
            "Pausa em segundos entre lotes "
            f"(sobrescreve LLM_BATCH_DELAY_SECONDS; padrão: {DEFAULT_LLM_BATCH_DELAY_SECONDS:.0f})."
        ),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help=(
            "Timeout por requisição LLM em segundos "
            f"(sobrescreve LLM_TIMEOUT_SECONDS; padrão: {DEFAULT_LLM_TIMEOUT_SECONDS:.0f})."
        ),
    )
    parser.add_argument(
        "--stream",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Ativa/desativa streaming na chamada LLM (sobrescreve LLM_STREAM).",
    )
    parser.add_argument(
        "--max-summary-chars",
        type=int,
        default=None,
        help=(
            "Limite de caracteres do resumo bruto enviado ao LLM "
            f"(sobrescreve LLM_MAX_SUMMARY_CHARS; padrão: {DEFAULT_LLM_MAX_SUMMARY_CHARS})."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Executa a coleta e validação sem gravar arquivos.",
    )
    parser.add_argument(
        "--write-empty",
        action="store_true",
        help="Grava edição mesmo se total_items for 0.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.extract_html:
        return extract_from_html(args.extract_html, in_place=args.in_place)
    if args.check_sources:
        return check_sources()
    return run_daily(
        lookback_hours=args.lookback_hours,
        dry_run=args.dry_run,
        write_empty=args.write_empty,
        batch_size=args.batch_size,
        batch_delay=args.batch_delay,
        timeout_seconds=args.timeout,
        use_stream=args.stream,
        max_summary_chars=args.max_summary_chars,
    )


if __name__ == "__main__":
    raise SystemExit(main())