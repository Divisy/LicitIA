"""Match an uploaded acta to a RUP row by contract number, or by entity and value."""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Optional

from app.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_STOP_WORDS = {
    "CONTRATO",
    "OBRA",
    "PUBLICA",
    "PUBLICO",
    "NO",
    "NRO",
    "NUMERO",
    "NUM",
    "DE",
    "DEL",
    "LA",
    "EL",
    "LOS",
    "LAS",
}

_CONTRACT_RES = (
    re.compile(
        r"contrato\s+(?:de\s+obra(?:\s+p[uú]blica)?\s+)?"
        r"(?:n[oº°\.]*|n[uú]mero|num\.?)?\s*[:\.]?\s*"
        r"([A-Za-z0-9][A-Za-z0-9./\-]*(?:\s+de\s+\d{1,2}\.?\d{3}|\s+de\s+\d{4})?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"contrato\s+n[oº°\.]*\s*[:\.]?\s*([A-Za-z0-9][^\n,]{2,50})",
        re.IGNORECASE,
    ),
)

_FILENAME_RE = re.compile(
    r"contrato\s*(?:n[oº°\.]*|n[uú]mero)?\s*[:\.]?\s*"
    r"([A-Za-z0-9][A-Za-z0-9./\- ]{1,50}?)(?:\.pdf)?$",
    re.IGNORECASE,
)

_PARTY_STOP = {
    "DE",
    "DEL",
    "LA",
    "EL",
    "LOS",
    "LAS",
    "Y",
    "E",
    "A",
    "EN",
    "POR",
    "AL",
}

_ENTITY_RE = re.compile(
    r"(?:entidad\s+contratante|contratante)\s*[:\-]\s*([^\n]{4,140})",
    re.IGNORECASE,
)
_CONTRACTOR_RE = re.compile(
    r"(?:nombre\s+del\s+contratista|contratista)\s*[:\-]\s*([^\n]{4,140})",
    re.IGNORECASE,
)
_SMMLV_RE = re.compile(
    r"(\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?)\s*(?:smmlv|smlmv|smlv)\b",
    re.IGNORECASE,
)
_PESOS_RE = re.compile(
    r"\$\s*(\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d{4,})",
)


@dataclass
class ActaIdentity:
    contract_number: Optional[str] = None
    object_text: Optional[str] = None
    entity: Optional[str] = None
    contractor: Optional[str] = None
    amount_smmlv: Optional[float] = None
    amount_cop: Optional[float] = None


@dataclass
class ContractMatch:
    status: str
    rows: list = field(default_factory=list)
    detail: str = ""
    reason: str = ""


def _fold(value: str) -> str:
    text = unicodedata.normalize("NFKD", value or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.upper().replace(".", " ")


def _canon(token: str) -> str:
    if token.isdigit():
        return str(int(token))
    return token


def contract_parts(value: str) -> tuple[set[str], set[str]]:
    """Identifying tokens and years. Years do not identify the contract alone."""
    folded = _fold(value)
    folded = re.sub(r"[^A-Z0-9]+", " ", folded)
    keys: set[str] = set()
    years: set[str] = set()
    for raw in folded.split():
        if raw in _STOP_WORDS:
            continue
        token = _canon(raw)
        if re.fullmatch(r"(19|20)\d{2}", token):
            years.add(token)
            continue
        if len(token) >= 2 or token.isdigit():
            keys.add(token)
    return keys, years


def same_contract(stored: str, found: str) -> bool:
    """True when the acta number contains every identifier of the stored contract."""
    stored_keys, stored_years = contract_parts(stored)
    found_keys, found_years = contract_parts(found)
    if not stored_keys or not found_keys:
        return False
    if stored_years and found_years and stored_years.isdisjoint(found_years):
        return False
    return stored_keys.issubset(found_keys)


def match_contract_rows(experiences, found_number: str) -> ContractMatch:
    hits = [
        row
        for row in experiences
        if same_contract(getattr(row, "contract_number", None) or "", found_number)
    ]
    if not hits:
        return ContractMatch(
            status="unmatched",
            detail="Ningún contrato del RUP tiene ese número.",
        )
    groups: dict[tuple, list] = {}
    for row in hits:
        keys, years = contract_parts(getattr(row, "contract_number", None) or "")
        groups.setdefault((frozenset(keys), frozenset(years)), []).append(row)
    if len(groups) > 1:
        labels = sorted(
            {
                (getattr(row, "contract_number", None) or "").strip()
                for row in hits
            }
        )
        return ContractMatch(
            status="ambiguous",
            rows=hits,
            detail="El número coincide con más de un contrato: " + ", ".join(labels),
        )
    return ContractMatch(status="assigned", rows=hits)


def _party_tokens(value: str) -> set[str]:
    folded = re.sub(r"[^A-Z0-9]+", " ", _fold(value))
    return {token for token in folded.split() if token not in _PARTY_STOP and len(token) >= 3}


def same_party(stored: str, found: str) -> bool:
    """True when the shorter name is contained in the longer one."""
    stored_tokens = _party_tokens(stored)
    found_tokens = _party_tokens(found)
    if not stored_tokens or not found_tokens:
        return False
    smaller, larger = (
        (stored_tokens, found_tokens)
        if len(stored_tokens) <= len(found_tokens)
        else (found_tokens, stored_tokens)
    )
    return smaller.issubset(larger)


def _parse_amount(raw: str) -> Optional[float]:
    text = (raw or "").strip().replace(" ", "")
    if not text:
        return None
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(".", "").replace(",", ".")
    elif text.count(".") > 1 or re.fullmatch(r"\d{1,3}(\.\d{3})+", text):
        text = text.replace(".", "")
    try:
        value = float(text)
    except ValueError:
        return None
    if value <= 0:
        return None
    return value


def _values_close(left: float, right: float, *, absolute: float, relative: float) -> bool:
    gap = abs(left - right)
    return gap <= max(absolute, relative * max(left, right))


def _row_matches_value(row, identity: ActaIdentity) -> bool:
    if identity.amount_smmlv is not None:
        stored = getattr(row, "amount_smmlv", None)
        if stored is not None and _values_close(
            float(stored), identity.amount_smmlv, absolute=0.5, relative=0.002
        ):
            return True
    if identity.amount_cop is not None:
        stored = getattr(row, "amount", None)
        if stored is not None and _values_close(
            float(stored), identity.amount_cop, absolute=1000, relative=0.005
        ):
            return True
    return False


def match_rows_by_entity_and_value(experiences, identity: ActaIdentity) -> ContractMatch:
    """Attach an acta to the RUP row with the same entity and the same value.

    When that value is shared by more than one row, the contractor must match too.
    """
    if not (identity.entity or "").strip():
        return ContractMatch(status="unmatched", detail="No se leyó la entidad en el acta.")
    if identity.amount_smmlv is None and identity.amount_cop is None:
        return ContractMatch(status="unmatched", detail="No se leyó el valor en el acta.")

    candidates = [
        row
        for row in experiences
        if same_party(getattr(row, "contracting_entity", None) or "", identity.entity or "")
        and _row_matches_value(row, identity)
    ]
    if not candidates:
        return ContractMatch(
            status="unmatched",
            detail="Ningún contrato del RUP tiene esa entidad y ese valor.",
        )
    if len(candidates) == 1:
        return ContractMatch(status="assigned", rows=candidates, reason="entity_value")

    if (identity.contractor or "").strip():
        narrowed = [
            row
            for row in candidates
            if same_party(getattr(row, "contractor_name", None) or "", identity.contractor or "")
        ]
        if len(narrowed) == 1:
            return ContractMatch(status="assigned", rows=narrowed, reason="entity_value")
        if len(narrowed) > 1:
            labels = sorted(
                {(getattr(row, "contract_number", None) or "").strip() for row in narrowed}
            )
            return ContractMatch(
                status="ambiguous",
                rows=narrowed,
                detail="La entidad, el valor y el contratista coinciden con más de un contrato: "
                + ", ".join(label for label in labels if label),
            )
    labels = sorted({(getattr(row, "contract_number", None) or "").strip() for row in candidates})
    return ContractMatch(
        status="ambiguous",
        rows=candidates,
        detail="El valor coincide con más de un contrato de esa entidad: "
        + ", ".join(label for label in labels if label),
    )


_NAME_STOP = _PARTY_STOP | {
    "CERT",
    "CERTIFICACION",
    "CER",
    "OBRA",
    "CONSORCIO",
    "CONTRATO",
    "NUMERO",
    "PDF",
    "DIC",
    "LOCAL",
    "ALCALDIA",
    "OT",
    "SOPORTES",
    "CON",
}


def _filename_tokens(filename: str) -> list[str]:
    folded = re.sub(r"[^A-Z0-9]+", " ", _fold(filename))
    return [token for token in folded.split() if token not in _NAME_STOP and len(token) >= 3]


def _filename_phrases(tokens: list[str]) -> list[str]:
    phrases = [f"{tokens[index]} {tokens[index + 1]}" for index in range(len(tokens) - 1)]
    phrases.extend(token for token in tokens if len(token) >= 5)
    return sorted(set(phrases), key=len, reverse=True)


def _row_name_blob(row) -> str:
    return _fold(
        " ".join(
            [
                getattr(row, "contractor_name", None) or "",
                getattr(row, "contracting_entity", None) or "",
            ]
        )
    )


def _labels(rows) -> str:
    labels = sorted({(getattr(row, "contract_number", None) or "").strip() for row in rows})
    labels = [label for label in labels if label]
    if len(labels) > 6:
        return ", ".join(labels[:6]) + f" y {len(labels) - 6} más"
    return ", ".join(labels)


def match_rows_by_document_name(experiences, filename: str, identity: ActaIdentity) -> ContractMatch:
    """Use a distinctive name in the file, such as the consortium, when it hits one row."""
    phrases = _filename_phrases(_filename_tokens(filename))
    if not phrases:
        return ContractMatch(
            status="unmatched",
            detail="El nombre del archivo no identifica un contrato del RUP.",
        )
    best_phrase = ""
    best_hits: list = []
    for phrase in phrases:
        hits = [row for row in experiences if phrase in _row_name_blob(row)]
        if not hits:
            continue
        if (
            not best_hits
            or len(hits) < len(best_hits)
            or (len(hits) == len(best_hits) and len(phrase) > len(best_phrase))
        ):
            best_phrase = phrase
            best_hits = hits
    if not best_hits:
        return ContractMatch(
            status="unmatched",
            detail="Ningún contrato del RUP coincide con el nombre del archivo.",
        )
    if len(best_hits) > 1 and (
        identity.amount_smmlv is not None or identity.amount_cop is not None
    ):
        valued = [row for row in best_hits if _row_matches_value(row, identity)]
        if len(valued) == 1:
            return ContractMatch(status="assigned", rows=valued, reason="name")
        if valued:
            best_hits = valued
    if len(best_hits) == 1:
        return ContractMatch(status="assigned", rows=best_hits, reason="name")
    return ContractMatch(
        status="ambiguous",
        rows=best_hits,
        detail=f"El archivo coincide con más de un contrato ({best_phrase.title()}): {_labels(best_hits)}.",
    )


def extract_acta_parties_and_value(text: str) -> tuple[Optional[str], Optional[str], Optional[float], Optional[float]]:
    """Entity, contractor, SMMLV and pesos printed on an acta."""
    cleaned = re.sub(r"[ \t]+", " ", text or "")
    entity = None
    entity_match = _ENTITY_RE.search(cleaned)
    if entity_match:
        entity = re.sub(r"\s+", " ", entity_match.group(1)).strip(" .,:;-")[:180] or None
    contractor = None
    contractor_match = _CONTRACTOR_RE.search(cleaned)
    if contractor_match:
        contractor = re.sub(r"\s+", " ", contractor_match.group(1)).strip(" .,:;-")[:180] or None
    smmlv = None
    smmlv_match = _SMMLV_RE.search(cleaned)
    if smmlv_match:
        smmlv = _parse_amount(smmlv_match.group(1))
    pesos = None
    pesos_match = _PESOS_RE.search(cleaned)
    if pesos_match:
        pesos = _parse_amount(pesos_match.group(1))
    return entity, contractor, smmlv, pesos


def extract_contract_number_from_text(text: str) -> Optional[str]:
    cleaned = re.sub(r"[ \t]+", " ", text or "")
    for pattern in _CONTRACT_RES:
        match = pattern.search(cleaned)
        if not match:
            continue
        number = re.sub(r"\s+", " ", match.group(1)).strip(" .,:;-")
        if contract_parts(number)[0]:
            return number[:80]
    return None


def extract_contract_number_from_filename(filename: str) -> Optional[str]:
    stem = re.sub(r"\.pdf$", "", (filename or "").strip(), flags=re.IGNORECASE)
    match = _FILENAME_RE.search(stem)
    if not match:
        return None
    number = re.sub(r"\s+", " ", match.group(1)).strip(" .,:;-")
    if not contract_parts(number)[0]:
        return None
    return number[:80]


def read_acta_identity(content: bytes) -> ActaIdentity:
    """Read the contract number and object. Scans use one vision call."""
    from app.services.specific_experience import (
        _letter_count,
        _page_texts,
        extract_objeto_from_text_with_llm,
        extract_specific_experience_from_text,
    )

    native = "\n".join(_page_texts(content or b""))
    if _letter_count(native) >= 40:
        objeto = extract_specific_experience_from_text(native)
        if not objeto:
            objeto = extract_objeto_from_text_with_llm(native)
        entity, contractor, smmlv, pesos = extract_acta_parties_and_value(native)
        identity = ActaIdentity(
            contract_number=extract_contract_number_from_text(native),
            object_text=objeto,
            entity=entity,
            contractor=contractor,
            amount_smmlv=smmlv,
            amount_cop=pesos,
        )
        if identity.entity or identity.amount_smmlv is not None or identity.amount_cop is not None:
            return identity
        vision = _vision_identity(content)
        identity.entity = vision.entity
        identity.contractor = identity.contractor or vision.contractor
        identity.amount_smmlv = vision.amount_smmlv
        identity.amount_cop = vision.amount_cop
        identity.contract_number = identity.contract_number or vision.contract_number
        identity.object_text = identity.object_text or vision.object_text
        return identity
    return _vision_identity(content)


def _vision_identity(content: bytes) -> ActaIdentity:
    if not settings.OPENAI_API_KEY:
        logger.warning("Acta assignment OCR skipped: missing OPENAI_API_KEY")
        return ActaIdentity()
    from openai import OpenAI

    from app.services.specific_experience import _clean_objeto, render_acta_page_jpegs

    try:
        pages = render_acta_page_jpegs(content, page_numbers=[1, 2])
    except Exception as exc:
        logger.warning("Could not render acta for assignment: %s", exc)
        return ActaIdentity()
    if not pages:
        return ActaIdentity()

    import base64

    user_content: list[dict] = [
        {
            "type": "text",
            "text": (
                "Este PDF es un certificado o acta de un contrato público colombiano. "
                "Devuelve JSON: {\"contract_number\": \"número y año\", \"objeto\": \"texto\", "
                "\"entity\": \"entidad contratante\", \"contractor\": \"contratista\", "
                "\"value_smmlv\": number|null, \"value_cop\": number|null}. "
                "contract_number es el número del contrato, con el año si aparece. "
                "No uses la cédula ni el NIT como número. "
                "entity es la entidad contratante. contractor es quien ejecutó el contrato. "
                "value_smmlv es el valor en SMMLV si está escrito. value_cop es el valor en pesos si está escrito. "
                "objeto es la frase de en qué consistió el contrato, no la lista numerada de obras. "
                "Si falta un dato, usa null. No inventes."
            ),
        }
    ]
    for page_no, image_bytes in pages:
        encoded = base64.b64encode(image_bytes).decode("ascii")
        user_content.append({"type": "text", "text": f"Página {page_no}:"})
        user_content.append(
            {
                "type": "image_url",
                "image_url": {
                    "url": f"data:image/jpeg;base64,{encoded}",
                    "detail": "high",
                },
            }
        )
    try:
        client = OpenAI(api_key=settings.OPENAI_API_KEY, timeout=40.0, max_retries=0)
        response = client.chat.completions.create(
            model=settings.OPENAI_MODEL_NAME or "gpt-4o-mini",
            messages=[
                {
                    "role": "system",
                    "content": "Lees actas de obra colombianas. Responde únicamente JSON válido.",
                },
                {"role": "user", "content": user_content},
            ],
            temperature=0.0,
            max_tokens=900,
            response_format={"type": "json_object"},
        )
        payload = json.loads(response.choices[0].message.content or "{}")
    except Exception as exc:
        logger.warning("Acta assignment vision failed: %s", exc)
        return ActaIdentity()
    if not isinstance(payload, dict):
        return ActaIdentity()
    number = payload.get("contract_number")
    objeto = payload.get("objeto")
    cleaned_number = None
    if isinstance(number, str):
        cleaned_number = re.sub(r"\s+", " ", number).strip(" .,:;-")[:80] or None
        if cleaned_number and not contract_parts(cleaned_number)[0]:
            cleaned_number = None
    cleaned_object = _clean_objeto(objeto) if isinstance(objeto, str) else None

    def _text_field(key: str) -> Optional[str]:
        raw = payload.get(key)
        if not isinstance(raw, str):
            return None
        cleaned = re.sub(r"\s+", " ", raw).strip(" .,:;-")
        return cleaned[:180] or None

    def _number_field(key: str) -> Optional[float]:
        raw = payload.get(key)
        if isinstance(raw, (int, float)) and raw > 0:
            return float(raw)
        if isinstance(raw, str):
            return _parse_amount(raw)
        return None

    return ActaIdentity(
        contract_number=cleaned_number,
        object_text=cleaned_object,
        entity=_text_field("entity"),
        contractor=_text_field("contractor"),
        amount_smmlv=_number_field("value_smmlv"),
        amount_cop=_number_field("value_cop"),
    )
