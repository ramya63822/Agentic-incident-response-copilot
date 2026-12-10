
"""Load and chunk runbooks and historical incidents for RAG."""

import hashlib
import json
import re
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent

RUNBOOK_DIR = BASE_DIR / "data" / "runbooks"
HISTORICAL_INCIDENTS_FILE = (
    BASE_DIR / "data" / "incidents" / "historical_incidents.json"
)

CHUNK_SIZE = 800
CHUNK_OVERLAP = 120

FRONT_MATTER_DELIMITER = "---"
HEADING_PATTERN = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)


def parse_front_matter(text: str) -> tuple[dict[str, str], str]:
    """Split an optional ``---`` key: value header from Markdown text.

    Only simple ``key: value`` lines are supported. Returns the metadata
    and the body without the header (so chunk content is unaffected).
    """
    lines = text.lstrip().splitlines()
    if not lines or lines[0].strip() != FRONT_MATTER_DELIMITER:
        return {}, text

    metadata: dict[str, str] = {}
    for end, line in enumerate(lines[1:], start=1):
        if line.strip() == FRONT_MATTER_DELIMITER:
            body = "\n".join(lines[end + 1:])
            return metadata, body
        if ":" in line:
            key, value = line.split(":", 1)
            metadata[key.strip().lower()] = value.strip()

    # No closing delimiter: treat the whole file as body.
    return {}, text


def split_tags(value) -> list[str]:
    """Normalise comma-separated or list tags to a clean list."""
    if value is None:
        return []
    items = value if isinstance(value, list) else str(value).split(",")
    return [str(item).strip() for item in items if str(item).strip()]


def encode_tags(tags: list[str]) -> str:
    """Encode tags for ChromaDB metadata, which only accepts scalars."""
    return ",".join(tags)


def section_for_chunk(body: str, chunk: str) -> str | None:
    """Return the nearest Markdown heading at or before the chunk."""
    position = body.find(chunk)
    if position == -1:
        return None
    end = position + min(len(chunk), 1)
    section = None
    for match in HEADING_PATTERN.finditer(body):
        if match.start() <= position or match.start() < end:
            section = match.group(2)
        else:
            break
    return section


def load_documents() -> list[dict]:
    """Load runbooks and historical incidents."""
    documents = []

    # Load Markdown runbooks.
    if RUNBOOK_DIR.exists():
        for path in sorted(RUNBOOK_DIR.glob("*.md")):
            front_matter, body = parse_front_matter(
                path.read_text(encoding="utf-8")
            )
            content = body.strip()

            if content:
                title_match = HEADING_PATTERN.search(content)
                documents.append({
                    "source": path.name,
                    "content": content,
                    "type": "runbook",
                    "title": front_matter.get("title")
                    or (title_match.group(2) if title_match else path.stem),
                    "categories": split_tags(front_matter.get("categories")),
                    "services": split_tags(front_matter.get("services")),
                })

    # Load historical incident records.
    if HISTORICAL_INCIDENTS_FILE.exists():
        with HISTORICAL_INCIDENTS_FILE.open(
            "r", encoding="utf-8"
        ) as file:
            historical_data = json.load(file)

        if isinstance(historical_data, dict):
            historical_data = historical_data.get("incidents", [])

        if not isinstance(historical_data, list):
            raise ValueError("Historical incidents must be a list")

        for incident in historical_data:
            if not isinstance(incident, dict):
                continue

            content = "\n".join(
                f"{key}: {json.dumps(value, ensure_ascii=False)}"
                for key, value in incident.items()
            )

            documents.append({
                "source": "historical_incidents.json",
                "content": content,
                "type": "historical_incident",
                "incident_id": str(
                    incident.get("incident_id", "unknown")
                ),
                "title": str(incident.get("title", "")),
                "categories": split_tags(incident.get("categories")),
                "services": split_tags(
                    incident.get("services") or incident.get("service")
                ),
            })

    return documents



def chunk_text(
    text: str,
    chunk_size: int = CHUNK_SIZE,
    overlap: int = CHUNK_OVERLAP,
) -> list[str]:
    """Split text into overlapping chunks using natural boundaries."""

    if chunk_size < 1:
        raise ValueError("chunk_size must be positive")

    if overlap < 0 or overlap >= chunk_size:
        raise ValueError(
            "overlap must be non-negative and smaller than chunk_size"
        )

    text = text.strip()

    if not text:
        return []

    chunks = []
    start = 0

    while start < len(text):
        end = min(start + chunk_size, len(text))

        if end < len(text):
            # Prefer paragraph boundary.
            boundary = text.rfind("\n\n", start, end)

            # Otherwise prefer sentence boundary.
            if boundary == -1:
                boundary = max(
                    text.rfind(". ", start, end),
                    text.rfind("? ", start, end),
                    text.rfind("! ", start, end),
                )

            # Otherwise prefer word boundary.
            if boundary == -1:
                boundary = text.rfind(" ", start, end)

            if boundary > start:
                end = boundary

        chunk = text[start:end].strip()

        if chunk:
            chunks.append(chunk)

        if end >= len(text):
            break

        # Calculate overlap and align the next start to a word.
        next_start = max(start + 1, end - overlap)

        while next_start < end and text[next_start].isalnum():
            next_start += 1

        start = next_start

    return chunks

def build_chunks() -> list[dict]:
    """Convert loaded documents into chunks with stable IDs."""
    chunks = []

    for document in load_documents():
        for index, content in enumerate(
            chunk_text(document["content"])
        ):
            identity = (
                f'{document["source"]}:'
                f'{document.get("incident_id", "")}:'
                f'{index}:'
                f'{content}'
            )

            chunk_id = hashlib.sha256(
                identity.encode("utf-8")
            ).hexdigest()

            metadata = {
                "source": document["source"],
                "type": document["type"],
                "chunk_index": index,
            }

            if "incident_id" in document:
                metadata["incident_id"] = document["incident_id"]

            # Optional retrieval metadata (ChromaDB rejects None values).
            if document.get("title"):
                metadata["title"] = document["title"]

            if document.get("categories"):
                metadata["categories"] = encode_tags(document["categories"])

            if document.get("services"):
                metadata["services"] = encode_tags(document["services"])

            if document["type"] == "runbook":
                section = section_for_chunk(document["content"], content)
                if section:
                    metadata["section"] = section

            chunks.append({
                "id": chunk_id,
                "content": content,
                "metadata": metadata,
            })

    return chunks
