from __future__ import annotations

import argparse
import calendar
import json
import os
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from zoneinfo import ZoneInfo

import feedparser
import httpx
from bs4 import BeautifulSoup
from openai import OpenAI
from pydantic import BaseModel, Field, ValidationError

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

CategoryId = Literal[
    "artigos",
    "estudos",
    "noticias-de-mercado",
    "evolucao",
    "implantacao",
    "boas-praticas",
    "inovacao",
]

CATEGORY_PREFIX: dict[CategoryId, str] = {
    "artigos": "art",
    "estudos": "est",
    "noticias-de-mercado": "mkt",
    "evolucao": "evo",
    "implantacao": "imp",
    "boas-praticas": "bp",
    "inovacao": "ino",
}

DEFAULT_CATEGORIES: list[dict[str, Any]] = [
    {
        "id": "artigos",
        "order": 1,
        "label": "Artigos",
        "subtitle": "Relatos de engenharia e arquiteturas de referência",
    },
    {
        "id": "estudos",
        "order": 2,
        "label": "Estudos",
        "subtitle": "Papers e whitepapers",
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

# Fontes padrão. Recomenda-se validar endpoints com `--check-sources`
# ou sobrescrevê-los em `config/sources.json`.
DEFAULT_SOURCES: list[dict[str, str]] = [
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
]

TRACKING_PARAMS = {"fbclid", "gclid", "mc_cid", "mc_eid", "ref"}


# ---------------------------------------------------------------------------
# Modelos Pydantic (contrato exato de data/latest.json e data/manifest.json)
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
    region: str
    source: str
    summary: str
    url: str
    secondary_links: list[SecondaryLink] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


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
    coverage: list[str] = Field(default_factory=lambda: ["EUA", "Europa", "China", "Global"])
    note: str
    total_items: int


class BriefingEdition(BaseModel):
    meta: EditionMeta
    categories: list[CategoryDef]
    radar: dict[str, Any] = Field(default_factory=dict)
    items: list[BriefingItem] = Field(default_factory=list)


class ManifestEntry(BaseModel):
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    label: str
    path: str
    item_count: int
    is_inaugural: bool = False


class Manifest(BaseModel):
    latest: str
    editions: list[ManifestEntry]


# Contrato esperado na resposta estruturada do LLM
class LLMBriefingItem(BaseModel):
    category: CategoryId
    title: str
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    date_label: str
    region: str
    source: str
    summary: str
    url: str
    secondary_links: list[SecondaryLink] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list, max_length=6)


class LLMSelection(BaseModel):
    items: list[LLMBriefingItem] = Field(default_factory=list)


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

    # arXiv costuma retornar http:// nos campos Atom; promove para https://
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
            print(f"[aviso] manifest.json inválido, recriando ({exc})", file=sys.stderr)

    editions.append(
        ManifestEntry(
            date=edition.meta.edition_date,
            label=edition.meta.edition_label,
            path=f"./data/archive/{edition.meta.edition_date}.json",
            item_count=edition.meta.total_items,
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
        print(f"[erro] Arquivo não encontrado: {html_path}", file=sys.stderr)
        return 1

    raw_html = html_path.read_text(encoding="utf-8")
    soup = BeautifulSoup(raw_html, "html.parser")
    head = soup.head or soup.new_tag("head")
    if soup.head is None and soup.html is not None:
        soup.html.insert(0, head)

    # 1. Extrai todos os blocos <style> para styles.css
    style_tags = soup.find_all("style")
    css_chunks = [tag.get_text() for tag in style_tags if tag.get_text().strip()]
    if css_chunks:
        styles_content = "\n\n".join(chunk.strip() for chunk in css_chunks) + "\n"
        write_text(ROOT / "styles.css", styles_content)
        print(f"[ok] styles.css escrito ({len(styles_content)} caracteres).")

        for tag in style_tags:
            tag.decompose()

        css_link = soup.new_tag("link", rel="stylesheet", href="./styles.css")
        head.append(css_link)
    else:
        print("[info] Nenhum bloco <style> inline encontrado.")

    # 2. Analisa blocos <script> inline (ignora scripts externos com src)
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
                    print(
                        f"[ok] Edição validada extraída para data/archive/"
                        f"{edition.meta.edition_date}.json e data/latest.json."
                    )
                else:
                    out = EXTRACTED_DIR / f"inline_json_{idx}.json"
                    write_json(out, parsed)
                    print(f"[ok] JSON inline salvo em {out.relative_to(ROOT)}.")
            except (json.JSONDecodeError, ValidationError) as exc:
                out = EXTRACTED_DIR / f"inline_json_{idx}.raw.txt"
                write_text(out, body + "\n")
                print(f"[aviso] Falha ao validar JSON inline ({exc}); salvo em {out}.")
            script.decompose()
            continue

        # Script JS comum: preserva integralmente em app.js e também inspeciona
        # literais grandes de dados (ex.: const DATA = {...}; const ITEMS = [...];)
        js_chunks.append(body)
        for match in decl_pattern.finditer(body):
            var_name = match.group(1)
            val_start = match.end()
            balanced = find_balanced_literal(body, val_start)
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
                print(
                    f"[info] Literal JS '{var_name}' salvo em {out_js.relative_to(ROOT)} "
                    "(ajuste para JSON válido se for mover para data/)."
                )
                continue

            if isinstance(parsed_var, dict) and {"meta", "items"}.issubset(parsed_var.keys()):
                try:
                    edition = BriefingEdition.model_validate(parsed_var)
                    save_edition(edition, is_inaugural=True)
                    structured_found = True
                    print(
                        f"[ok] Variável '{var_name}' validada e gravada em "
                        f"data/archive/{edition.meta.edition_date}.json."
                    )
                    continue
                except ValidationError:
                    pass

            out_json = EXTRACTED_DIR / f"{var_name}.json"
            write_json(out_json, parsed_var)
            print(f"[ok] Variável JSON '{var_name}' salva em {out_json.relative_to(ROOT)}.")

        script.decompose()

    if js_chunks:
        app_js_content = "\n\n".join(js_chunks) + "\n"
        write_text(ROOT / "app.js", app_js_content)
        print(f"[ok] app.js escrito ({len(app_js_content)} caracteres).")

        body_tag = soup.body or soup
        js_tag = soup.new_tag("script", src="./app.js", defer="")
        body_tag.append(js_tag)
    else:
        print("[info] Nenhum bloco <script> inline de runtime encontrado.")

    # 3. Escreve HTML refatorado (não sobrescreve original sem --in-place)
    target_html = html_path if in_place else html_path.with_name("index.refactored.html")
    if in_place:
        backup_path = html_path.with_suffix(".html.bak")
        shutil.copy2(html_path, backup_path)
        print(f"[ok] Backup salvo em {backup_path.name}.")

    write_text(target_html, str(soup))
    print(f"[ok] HTML refatorado salvo em {target_html.relative_to(ROOT)}.")

    if not structured_found:
        print(
            "[info] Nenhum objeto no schema BriefingEdition foi detectado automaticamente. "
            "Se o JS usa dados literais não-JSON, confira data/extracted/ e troque o carregamento "
            "em app.js por fetch('./data/latest.json')."
        )
    return 0


# ---------------------------------------------------------------------------
# MODO 2: Coleta, validação e geração diária via LLM
# ---------------------------------------------------------------------------


def load_sources() -> list[dict[str, str]]:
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
            try:
                resp = client.get(url)
                parsed = feedparser.parse(resp.content)
                count = len(parsed.entries)
                status = "OK" if resp.status_code == 200 and count > 0 else "ATENÇÃO"
                if status == "OK":
                    ok_count += 1
                print(f"[{status}] {name}: HTTP {resp.status_code}, {count} entradas — {url}")
            except httpx.HTTPError as exc:
                print(f"[ERRO] {name}: {exc} — {url}")

    print(f"\nResumo: {ok_count}/{len(sources)} fontes retornaram entradas válidas.")
    return 0 if ok_count == len(sources) else 2


def fetch_recent_entries(lookback_hours: int) -> list[RawEntry]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    sources = load_sources()
    seen_urls: set[str] = set()
    entries: list[RawEntry] = []

    # Evita repetir URLs já publicadas na edição imediatamente anterior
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
            region = src.get("region", "Global")
            feed_url = src["url"]
            try:
                resp = client.get(feed_url)
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                print(f"[aviso] Falha ao coletar '{name}': {exc}", file=sys.stderr)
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

    entries.sort(key=lambda e: e.published_at, reverse=True)
    return entries


def call_llm_curate(entries: list[RawEntry], edition_date: str) -> LLMSelection:
    api_key = os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY")
    base_url = os.getenv("LLM_BASE_URL") or None
    model = os.getenv("LLM_MODEL")

    if not api_key:
        raise RuntimeError("Defina LLM_API_KEY (ou OPENAI_API_KEY) no ambiente.")
    if not model:
        raise RuntimeError("Defina LLM_MODEL no ambiente (ex.: o modelo da sua API/Ollama).")

    client = OpenAI(api_key=api_key, base_url=base_url)

    system_prompt = (
        "Você é editor técnico de um one-page diário sobre GenAI, LLMs e arquitetura de "
        "sistemas de IA voltado para um arquiteto de sistemas especialista em IA.\n"
        "Regras estritas:\n"
        "1. Use EXCLUSIVAMENTE os itens fornecidos na entrada. Nunca invente fatos, números, "
        "datas ou URLs.\n"
        "2. Traduza títulos e resumos fielmente para português do Brasil, preservando siglas, "
        "nomenclaturas de modelos e termos técnicos no original (ex.: MoE, KV cache, RAG, LoRA, "
        "quantization, benchmarks, evals, Tool Calling, MCP).\n"
        "3. Foque cada resumo (2 a 4 frases diretas) no impacto arquitetural, operacional, "
        "de custo ou segurança.\n"
        "4. Classifique cada item relevante em UMA das 7 categorias exatas: "
        "'artigos', 'estudos', 'noticias-de-mercado', 'evolucao', 'implantacao', "
        "'boas-praticas', 'inovacao'. Se não houver item para uma categoria, simplesmente omita.\n"
        "5. Copie o campo `url` EXATAMENTE como recebido na entrada.\n"
        "6. Responda apenas com JSON válido no formato:\n"
        '{"items": [{"category": "...", "title": "...", "date": "YYYY-MM-DD", '
        '"date_label": "DD/MM/YYYY", "region": "...", "source": "...", '
        '"summary": "...", "url": "https://...", "secondary_links": [], "tags": ["..."]}]}'
    )

    candidate_payload = [
        {
            "source": e.source_name,
            "region": e.region,
            "title": e.title,
            "url": e.url,
            "published_date": e.published_at.astimezone(SAO_PAULO_TZ).strftime("%Y-%m-%d"),
            "published_label": e.published_at.astimezone(SAO_PAULO_TZ).strftime("%d/%m/%Y"),
            "summary": e.summary,
        }
        for e in entries[:60]
    ]

    user_prompt = (
        f"Data da edição: {edition_date}\n"
        "Itens coletados das últimas 24h (allowlist oficial):\n"
        + json.dumps(candidate_payload, ensure_ascii=False, indent=2)
    )

    response = client.chat.completions.create(
        model=model,
        temperature=0.1,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    )

    raw_content = response.choices[0].message.content or "{}"
    return LLMSelection.model_validate_json(raw_content)


def build_validated_edition(
    llm_result: LLMSelection,
    entries: list[RawEntry],
    edition_date: str,
    lookback_hours: int,
) -> BriefingEdition:
    allowlist: dict[str, RawEntry] = {canonicalize_url(e.url): e for e in entries}
    dedup_urls: set[str] = set()
    counters: dict[CategoryId, int] = {k: 0 for k in CATEGORY_PREFIX}
    final_items: list[BriefingItem] = []

    for item in llm_result.items:
        norm_url = canonicalize_url(item.url)
        if not is_valid_https_url(norm_url) or norm_url not in allowlist:
            print(f"[guardrail] Descartado (URL fora da allowlist): {item.url}", file=sys.stderr)
            continue
        if norm_url in dedup_urls:
            continue
        dedup_urls.add(norm_url)

        valid_secondary = [
            SecondaryLink(label=link.label, url=canonicalize_url(link.url))
            for link in item.secondary_links
            if is_valid_https_url(canonicalize_url(link.url))
            and canonicalize_url(link.url) in allowlist
        ]

        counters[item.category] += 1
        prefix = CATEGORY_PREFIX[item.category]
        item_id = f"{prefix}-{counters[item.category]:02d}"

        final_items.append(
            BriefingItem(
                id=item_id,
                category=item.category,
                title=item.title.strip(),
                date=item.date,
                date_label=item.date_label.strip(),
                region=item.region.strip() or allowlist[norm_url].region,
                source=item.source.strip() or allowlist[norm_url].source_name,
                summary=item.summary.strip(),
                url=allowlist[norm_url].url,
                secondary_links=valid_secondary,
                tags=[t.strip() for t in item.tags if t.strip()][:6],
            )
        )

    final_items.sort(key=lambda x: (CATEGORY_ORDER[x.category], x.id))

    # Preserva o bloco `radar` da edição anterior para manter o painel consistente
    radar_data: dict[str, Any] = {}
    if LATEST_PATH.exists():
        try:
            prev = BriefingEdition.model_validate_json(LATEST_PATH.read_text(encoding="utf-8"))
            radar_data = prev.radar
        except (ValidationError, json.JSONDecodeError):
            pass

    formatted_date = datetime.strptime(edition_date, "%Y-%m-%d").strftime("%d/%m/%Y")
    regions = sorted({item.region for item in final_items}) or ["Global"]

    return BriefingEdition(
        meta=EditionMeta(
            edition_date=edition_date,
            edition_label=f"Edição Diária — {formatted_date}",
            coverage=regions,
            note=(
                f"Curadoria automática com itens publicados nas últimas {lookback_hours}h "
                "e validados contra a allowlist de fontes oficiais. Categorias sem novidades "
                "validadas permanecem vazias."
            ),
            total_items=len(final_items),
        ),
        categories=[CategoryDef.model_validate(c) for c in DEFAULT_CATEGORIES],
        radar=radar_data,
        items=final_items,
    )


def run_daily(lookback_hours: int, dry_run: bool, write_empty: bool) -> int:
    now_brt = datetime.now(SAO_PAULO_TZ)
    edition_date = now_brt.strftime("%Y-%m-%d")

    entries = fetch_recent_entries(lookback_hours=lookback_hours)
    print(f"[info] {len(entries)} entradas novas coletadas (janela: {lookback_hours}h).")

    if not entries and not write_empty:
        print("[info] Sem novidades validadas na janela. Mantendo data/latest.json inalterado.")
        return 0

    if entries:
        llm_result = call_llm_curate(entries=entries, edition_date=edition_date)
    else:
        llm_result = LLMSelection(items=[])

    edition = build_validated_edition(
        llm_result=llm_result,
        entries=entries,
        edition_date=edition_date,
        lookback_hours=lookback_hours,
    )

    if edition.meta.total_items == 0 and not write_empty:
        print("[info] Nenhum item passou nos guardrails. Mantendo edição anterior.")
        return 0

    if dry_run:
        print(json.dumps(edition.model_dump(), ensure_ascii=False, indent=2))
        return 0

    save_edition(edition, is_inaugural=False)
    print(
        f"[ok] Edição {edition_date} gravada com {edition.meta.total_items} itens validados "
        "em data/archive/, data/latest.json e data/manifest.json."
    )
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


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
        default=int(os.getenv("LOOKBACK_HOURS", "24")),
        help="Janela retroativa de coleta em horas (padrão: 24).",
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
    )


if __name__ == "__main__":
    raise SystemExit(main())