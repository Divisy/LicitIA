"""Tender API endpoints."""
import asyncio
import threading

from fastapi import APIRouter, Depends, Query, HTTPException, UploadFile, File, Form
from sqlalchemy.orm import Session
from typing import List, Optional
from datetime import date, datetime, time, timedelta
from uuid import UUID

from app.core.db import SessionLocal, get_db
from app.core.logging import get_logger
from app.models.tender import Tender
from app.models.tender_document import TenderDocument
from app.services.document_storage import get_document_storage
from app.services.document_extraction import (
    deduplicate_visible_documents,
    ensure_missing_key_documents_for_tender,
)
from app.services.secop_documents import is_archive_filename
from app.schemas.tender import (
    TenderResponse,
    TenderListResponse,
    TenderDocumentResponse,
    TenderDocumentListResponse,
    ExperienceFitConfirmRequest,
)
from app.config import settings
from app.models.tender_summary import TenderSummary
from app.schemas.tender_summary import TenderSummaryResponse, TenderSummaryFieldResponse
from app.models.tender_requirements import TenderRequirements
from app.schemas.tender_requirements import (
    TenderRequirementsResponse,
    TenderRequirementSectionResponse,
    TenderRequirementItemResponse,
)
from app.services.experience_fit import present_general_experience_smmlv
from app.services.general_experience import (
    _general_experience_section,
    general_experience_reading_is_final,
    refresh_focused_general_experience,
)
from app.services.pliego_specific_experience import (
    apply_focused_specific_experience_section,
    refresh_focused_specific_experience,
    specific_experience_reading_is_final,
)
from app.services.tender_requirements.service import (
    EXTRACTION_VERSION,
    build_tender_requirements,
    financial_requirements_are_saved,
    financial_thresholds_need_reread,
    persist_tender_requirements,
    pliego_text_needs_reread,
    requirements_cache_is_stale,
)
from app.services.experience_matching import match_tender_against_experiences
from app.services.tender_lifecycle import filter_active_dashboard_tenders
from app.services.project_typology import parse_typology_params, typologies_intersect
from app.services.tender_summary.contract_kind import (
    apply_contract_kind_filter,
    contract_kind_label,
    detect_contract_kind,
    parse_contract_kind,
)
from app.services.tender_summary.service import (
    SUMMARY_EXTRACTION_VERSION,
    build_tender_summary,
    persist_tender_summary,
)
from app.services.manual_document_upload import save_manual_tender_document, validate_document_type

router = APIRouter()
logger = get_logger(__name__)
_detail_reads_lock = threading.Lock()
_detail_reads_started: set[str] = set()
_PENDING_READING = "El pliego se está leyendo. Vuelve a abrir el detalle en unos minutos."


def _read_tender_detail(tender_id: UUID) -> None:
    """Read summary and experience off the request so the panel does not wait on the pliego."""
    db = SessionLocal()
    try:
        tender = db.query(Tender).filter(Tender.id == tender_id).first()
        if tender is None:
            return
        if settings.TENDER_SUMMARY_EXTRACTION_ENABLED:
            summary = (
                db.query(TenderSummary).filter(TenderSummary.tender_id == tender_id).first()
            )
            if summary is None or not summary.summary_json:
                persist_tender_summary(db, tender, build_tender_summary(tender))
        if settings.TENDER_REQUIREMENTS_EXTRACTION_ENABLED:
            record = (
                db.query(TenderRequirements)
                .filter(TenderRequirements.tender_id == tender_id)
                .first()
            )
            payload = record.requirements_json if record is not None else None
            if (
                not financial_requirements_are_saved(payload)
                or pliego_text_needs_reread(payload)
                or financial_thresholds_need_reread(payload)
            ):
                saved_general = None
                saved_general_source = None
                saved_specific = None
                saved_specific_source = None
                if payload and general_experience_reading_is_final(payload):
                    saved_general = _general_experience_section(payload)
                    saved_general_source = payload.get("general_experience_source")
                if payload and specific_experience_reading_is_final(payload):
                    saved_specific = next(
                        (
                            section
                            for section in payload.get("sections") or []
                            if section.get("key") == "experiencia_especifica"
                        ),
                        None,
                    )
                    saved_specific_source = payload.get("specific_experience_source")
                payload = build_tender_requirements(
                    tender,
                    focused_general_section=saved_general,
                    focused_general_source=saved_general_source,
                    focused_specific_section=saved_specific,
                    focused_specific_source=saved_specific_source,
                )
            if not general_experience_reading_is_final(payload):
                payload = refresh_focused_general_experience(db, tender, payload)
            if not specific_experience_reading_is_final(payload):
                payload = refresh_focused_specific_experience(db, tender, payload)
            persist_tender_requirements(db, tender, payload)
    except Exception:
        logger.exception("Background detail read failed for tender %s", tender_id)
    finally:
        db.close()
        with _detail_reads_lock:
            _detail_reads_started.discard(str(tender_id))


def _schedule_tender_detail_read(tender_id: UUID) -> None:
    key = str(tender_id)
    with _detail_reads_lock:
        if key in _detail_reads_started:
            return
        _detail_reads_started.add(key)
    threading.Thread(
        target=_read_tender_detail,
        args=(tender_id,),
        name=f"tender-detail-{key[:8]}",
        daemon=True,
    ).start()


def _fit_experience_rows(db: Session, owner_email: Optional[str], company_name: Optional[str]) -> list:
    """Stored company contracts used by the two-step fit. Empty when no account is given."""
    if not ((owner_email or "").strip() or (company_name or "").strip()):
        return []
    from sqlalchemy import and_, or_

    from app.api.v1.experiences import ensure_acta_partidas_column
    from app.models.company_experience import CompanyExperience
    from app.services.rup_contract_kind import kind_payload_for_experience
    from app.services.rup_import import normalize_owner_email

    ensure_acta_partidas_column(db)
    email = normalize_owner_email(owner_email)
    query = db.query(CompanyExperience)
    if email and company_name:
        name = company_name.strip()
        query = query.filter(
            or_(
                CompanyExperience.owner_email == email,
                and_(
                    CompanyExperience.owner_email.is_(None),
                    CompanyExperience.company_name.ilike(f"%{name}%"),
                ),
            )
        )
    elif email:
        query = query.filter(CompanyExperience.owner_email == email)
    else:
        query = query.filter(CompanyExperience.company_name.ilike(f"%{company_name.strip()}%"))

    rows = []
    for experience in query.all():
        kind, _label = kind_payload_for_experience(
            engineering_area=experience.engineering_area,
            project_description=experience.project_description,
            category=experience.category,
            contract_number=experience.contract_number,
            specific_experience=experience.specific_experience,
            contract_kind=experience.contract_kind,
        )
        rows.append(
            {
                "experience_id": str(experience.id),
                "contract_number": experience.contract_number,
                "contracting_entity": experience.contracting_entity,
                "contract_kind": kind,
                "object_text": experience.specific_experience or "",
                "partidas": experience.acta_partidas or "",
                "amount_smmlv": float(experience.amount_smmlv)
                if experience.amount_smmlv is not None
                else None,
                "completion_date": experience.completion_date,
                "has_acta": bool((experience.specific_evidence_key or "").strip()),
            }
        )
    return rows


def _object_match_payload(tenders: list) -> list[dict]:
    """Copy the fields the matcher needs so the database lock can be released."""
    from app.services.tender_summary.contract_kind import detect_contract_kind

    return [
        {
            "id": str(tender.id),
            "kind": detect_contract_kind(tender).value,
            "object": tender.object_text or "",
        }
        for tender in tenders
    ]


def _prepare_object_matches(payload: list, fit_experiences: list) -> tuple[dict, set]:
    if not fit_experiences or not payload:
        return {}, set()
    from app.services.object_match import judge_object_matches_consensus

    return judge_object_matches_consensus(payload, fit_experiences)


def _prepare_experience_paragraph_matches(
    payload: list,
    fit_experiences: list,
    fit_context: dict,
    object_matches: dict,
) -> tuple[dict, set]:
    """Compare the pliego experience paragraphs with actas that already matched the tender object."""
    from app.services.experience_fit import experience_paragraphs
    from app.services.object_match import judge_object_matches_consensus

    synthetic = []
    for tender in payload:
        tender_id = tender["id"]
        matched = {str(item) for item in (object_matches.get(tender_id) or set())}
        if not matched:
            continue
        requirements = (fit_context.get(tender_id) or {}).get("requirements")
        general_text, specific_text, specific_required = experience_paragraphs(requirements)
        if not general_text:
            continue
        synthetic.append(
            {
                "id": f"{tender_id}::general",
                "kind": tender["kind"],
                "object": general_text,
                "candidate_ids": matched,
            }
        )
        if specific_required and specific_text:
            synthetic.append(
                {
                    "id": f"{tender_id}::specific",
                    "kind": tender["kind"],
                    "object": specific_text,
                    "candidate_ids": matched,
                }
            )
    if not synthetic:
        return {}, set()
    raw, failed = judge_object_matches_consensus(
        synthetic, fit_experiences, purpose="experience"
    )
    covered: dict[str, set] = {}
    failed_tenders: set[str] = set()
    for tender in payload:
        tender_id = tender["id"]
        general_key = f"{tender_id}::general"
        specific_key = f"{tender_id}::specific"
        if general_key in failed or specific_key in failed:
            failed_tenders.add(tender_id)
            continue
        if general_key not in raw:
            continue
        ids = set(raw[general_key])
        if specific_key in raw:
            ids &= set(raw[specific_key])
        covered[tender_id] = ids
    return covered, failed_tenders


def _fit_context(db: Session, tenders: list) -> dict[str, dict]:
    """Copy budget, date and stored general experience before the object comparison."""
    from app.models.tender_requirements import TenderRequirements

    ids = [tender.id for tender in tenders]
    stored = {}
    if ids:
        stored = {
            str(row.tender_id): row.requirements_json or {}
            for row in db.query(TenderRequirements)
            .filter(TenderRequirements.tender_id.in_(ids))
            .all()
        }
    return {
        str(tender.id): {
            "amount": float(tender.amount) if tender.amount is not None else None,
            "publication_date": tender.publication_date,
            "requirements": stored.get(str(tender.id)),
        }
        for tender in tenders
    }


def _fit_confirmations(db: Session, owner_email: Optional[str], tenders: list) -> dict[str, set[str]]:
    from app.services.match_store import ensure_match_store, get_confirmation
    from app.services.rup_import import normalize_owner_email

    email = normalize_owner_email(owner_email)
    if not email or not tenders:
        return {}
    ensure_match_store(db)
    found: dict[str, set[str]] = {}
    for tender in tenders:
        confirmed = get_confirmation(db, owner_email=email, tender_id=tender.id)
        if confirmed is not None:
            found[str(tender.id)] = confirmed
    return found


def _attach_experience_fit(
    response: TenderResponse,
    tender: Tender,
    fit_experiences: list,
    matched_ids: set[str],
    comparison_available: bool,
    context: Optional[dict] = None,
    paragraph_ids: Optional[set[str]] = None,
    paragraph_available: bool = True,
    confirmed_ids: Optional[set[str]] = None,
) -> None:
    if not fit_experiences:
        return
    from app.schemas.tender import ExperienceFit
    from app.services.experience_fit import (
        CANDIDATA,
        PUEDE_APLICAR,
        evaluate_experience_fit,
    )
    from app.services.match_store import confirmation_matches
    from app.services.tender_summary.contract_kind import detect_contract_kind

    context = context or {}
    result = evaluate_experience_fit(
        tender_kind=detect_contract_kind(tender).value,
        tender_object=tender.object_text or "",
        experiences=fit_experiences,
        matched_experience_ids=matched_ids,
        comparison_available=comparison_available,
        tender_amount=context.get("amount"),
        publication_date=context.get("publication_date"),
        requirements=context.get("requirements"),
        paragraph_matched_ids=paragraph_ids,
        paragraph_comparison_available=paragraph_available,
    )
    payload = result.as_dict()
    if result.status == CANDIDATA:
        current_ids = {
            str(row.experience_id)
            for row in result.contracts
            if row.in_general_sum
        }
        if confirmation_matches(confirmed_ids, current_ids):
            payload["status"] = PUEDE_APLICAR
            payload["reason"] = (
                "Confirmado: la suma de SMMLV cubre el mínimo de la experiencia general"
            )
    response.experience_fit = ExperienceFit.model_validate(payload)
    response.experience_match_score = None


@router.get("/tenders", response_model=TenderListResponse)
async def list_tenders(
    department: Optional[str] = Query(None, description="Filter by department"),
    contract_type: Optional[str] = Query(None, description="Filter by contract type (Tipo de contrato)"),
    contract_modality: Optional[str] = Query(None, description="Filter by contract modality (Modalidad de contratación)"),
    date_from: Optional[date] = Query(None, description="Filter by publication date from"),
    date_to: Optional[date] = Query(None, description="Filter by publication date to"),
    entity: Optional[str] = Query(
        None,
        description="Filter by contracting entity name (partial, case-insensitive)",
    ),
    typology: Optional[List[str]] = Query(
        None,
        description="Project typology filter (repeatable or CSV). OR among values.",
    ),
    match_experience: bool = Query(False, description="Ignored. Semantic match stays off."),
    experience_fit: Optional[str] = Query(
        None,
        description="puede_aplicar, candidata, no_aplica, or no_se_puede_afirmar",
    ),
    owner_email: Optional[str] = Query(None, description="Registered user email"),
    only_interventoria: bool = Query(False, description="Deprecated: use contract_kind=interventoria"),
    contract_kind: Optional[str] = Query(
        None,
        description="Filter by category: estudios_disenos, estudios_disenos_y_obra, interventoria, ejecucion_obra",
    ),
    min_match_score: float = Query(0.55, ge=0.0, le=1.0, description="Minimum match score (0-1), default 0.55 for better quality"),
    company_name: Optional[str] = Query(None, description="Company name for experience matching"),
    limit: int = Query(50, ge=1, le=1000, description="Number of results (higher limit allowed for experience matching)"),
    offset: int = Query(0, ge=0, description="Offset for pagination"),
    db: Session = Depends(get_db),
):
    """List active tenders (Publicado + apertura Abierto) with optional filters."""
    query = filter_active_dashboard_tenders(db.query(Tender))
    
    # Apply filters (relevance filter removed - experience matching is the main feature)
    
    if department:
        # Search in both department and municipality fields
        # This allows users to search for cities (municipios) as well as departments
        query = query.filter(
            (Tender.department.ilike(f"%{department}%")) |
            (Tender.municipality.ilike(f"%{department}%"))
        )
    
    if contract_type:
        query = query.filter(Tender.contract_type.ilike(f"%{contract_type}%"))
    
    if contract_modality:
        query = query.filter(Tender.contract_modality.ilike(f"%{contract_modality}%"))
    
    if date_from:
        query = query.filter(Tender.publication_date >= datetime.combine(date_from, time.min))

    if date_to:
        query = query.filter(
            Tender.publication_date < datetime.combine(date_to + timedelta(days=1), time.min)
        )

    entity_query = (entity or "").strip()
    if entity_query:
        query = query.filter(Tender.entity_name.ilike(f"%{entity_query}%"))
    
    kind = parse_contract_kind(contract_kind)
    if kind is not None:
        query = apply_contract_kind_filter(query, kind)
        logger.info("Filtered by contract_kind=%s", kind.value)
    elif only_interventoria:
        kind = parse_contract_kind("interventoria")
        if kind is not None:
            query = apply_contract_kind_filter(query, kind)
        logger.info("Filtered by only_interventoria (legacy): %s tenders", query.count())
    
    # Semantic similarity stays off. Experience fit uses stored actas and the pliego.
    experiences = []
    match_experience = False
    fit_experiences = _fit_experience_rows(db, owner_email, company_name)
    wanted_fit = (experience_fit or "").strip().lower() or None
    
    # If matching is required, we need to match tenders first, then paginate
    # OPTIMIZATION: 
    # - If only_interventoria is enabled, we already filtered to ~479 tenders (much faster)
    # - But we still limit to most recent to avoid timeout with AI processing
    # Process in smaller batches for better performance
    if match_experience and experiences:
        # OPTIMIZATION: Process 100 most recent tenders (as per SOLUCION_TIMEOUT_504.md)
        # With optimizations (truncated text, normalized embeddings, batches), this should be manageable
        # Processing in batches of 50 to avoid memory issues
        MAX_TENDERS_FOR_MATCHING = 100  # Process 100 most recent tenders as per optimization doc
        all_tenders = query.order_by(
            Tender.publication_date.desc().nulls_last()
        ).limit(MAX_TENDERS_FOR_MATCHING).all()
        
        # Match and filter tenders (process in batches for better performance)
        matched_items = []
        BATCH_SIZE = 50  # Process in batches of 50 as per SOLUCION_TIMEOUT_504.md
        
        # Process in batches and stop early if we have enough matches
        for i in range(0, len(all_tenders), BATCH_SIZE):
            batch = all_tenders[i:i + BATCH_SIZE]
            for tender in batch:
                match_score, matching_experiences = match_tender_against_experiences(
                    tender, experiences, min_score=min_match_score
                )
                
                # Only include if matches threshold
                if match_score >= min_match_score:
                    tender_response = TenderResponse.model_validate(tender)
                    tender_response.experience_match_score = match_score
                    tender_response.matching_experiences = matching_experiences if matching_experiences else None
                    matched_items.append(tender_response)
            
            # Early exit if we have enough matches (optimization)
            # Only stop early if we have significantly more than needed (2x limit) to ensure good results
            # This allows pagination to work properly
            if len(matched_items) >= limit * 2:  # Stop when we have 2x the limit for better pagination
                logger.info(f"Early exit: Found {len(matched_items)} matches (target: {limit * 2})")
                break
        
        # Sort by closing_date (most distant in future first), then by match score (highest first)
        # Handle None dates by putting them at the end
        # Use a tuple where first element is 0 for None dates (so they sort last when reverse=True)
        # and 1 for dates (so they sort first)
        matched_items.sort(
            key=lambda x: (
                0 if x.closing_date is None else 1,  # Put None closing dates last
                x.closing_date if x.closing_date is not None else datetime.min,  # Most distant future first
                -(x.experience_match_score or 0.0)  # Negative for descending (highest match first)
            ),
            reverse=True  # Reverse to get most distant future dates first
        )
        
        # Now apply pagination to matched results
        total = len(matched_items)
        items = matched_items[offset:offset + limit]
        
    else:
        selected_typologies = parse_typology_params(typology)
        ordered = query.order_by(
            Tender.closing_date.desc().nulls_last(),
            Tender.entity_name.asc()
        )
        if wanted_fit and not fit_experiences:
            return TenderListResponse(items=[], total=0, limit=limit, offset=offset)

        if selected_typologies or wanted_fit:
            all_tenders = ordered.all()
            kept = [
                tender
                for tender in all_tenders
                if not selected_typologies
                or typologies_intersect(tender.object_text or "", selected_typologies)
            ]
            payload = _object_match_payload(kept)
            fit_context = _fit_context(db, kept)
            confirmations = _fit_confirmations(db, owner_email, kept)
            db.commit()
            object_matches, failed_matches = await asyncio.to_thread(
                _prepare_object_matches, payload, fit_experiences
            )
            paragraph_matches, failed_paragraphs = await asyncio.to_thread(
                _prepare_experience_paragraph_matches,
                payload,
                fit_experiences,
                fit_context,
                object_matches,
            )
            fitted = []
            for tender in kept:
                tender_response = TenderResponse.model_validate(tender)
                tender_id = str(tender.id)
                _attach_experience_fit(
                    tender_response,
                    tender,
                    fit_experiences,
                    object_matches.get(tender_id, set()),
                    tender_id not in failed_matches,
                    fit_context.get(tender_id),
                    paragraph_matches.get(tender_id, set()),
                    tender_id not in failed_paragraphs,
                    confirmations.get(tender_id),
                )
                if wanted_fit and (
                    tender_response.experience_fit is None
                    or tender_response.experience_fit.status != wanted_fit
                ):
                    continue
                fitted.append(tender_response)
            total = len(fitted)
            items = fitted[offset : offset + limit]
        else:
            total = query.count()
            tenders = ordered.offset(offset).limit(limit).all()
            payload = _object_match_payload(tenders)
            fit_context = _fit_context(db, tenders)
            confirmations = _fit_confirmations(db, owner_email, tenders)
            db.commit()
            object_matches, failed_matches = await asyncio.to_thread(
                _prepare_object_matches, payload, fit_experiences
            )
            paragraph_matches, failed_paragraphs = await asyncio.to_thread(
                _prepare_experience_paragraph_matches,
                payload,
                fit_experiences,
                fit_context,
                object_matches,
            )
            items = []
            for tender in tenders:
                tender_response = TenderResponse.model_validate(tender)
                if experiences:
                    match_score, matching_experiences = match_tender_against_experiences(
                        tender, experiences, min_score=min_match_score
                    )
                    tender_response.experience_match_score = match_score if match_score > 0 else None
                    tender_response.matching_experiences = matching_experiences if matching_experiences else None
                tender_id = str(tender.id)
                _attach_experience_fit(
                    tender_response,
                    tender,
                    fit_experiences,
                    object_matches.get(tender_id, set()),
                    tender_id not in failed_matches,
                    fit_context.get(tender_id),
                    paragraph_matches.get(tender_id, set()),
                    tender_id not in failed_paragraphs,
                    confirmations.get(tender_id),
                )
                items.append(tender_response)
        
        # Sort items by closing_date (most distant future first), then by match score (highest first)
        items.sort(
            key=lambda x: (
                0 if x.closing_date is None else 1,  # Put None closing dates last
                x.closing_date if x.closing_date is not None else datetime.min,  # Most distant future first
                -(x.experience_match_score or 0.0)  # Negative for descending (highest match first)
            ),
            reverse=True  # Reverse to get most distant future dates first
        )
    
    return TenderListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/tenders/{tender_id}/experience-fit/confirm")
async def confirm_experience_fit(
    tender_id: UUID,
    payload: ExperienceFitConfirmRequest,
    owner_email: Optional[str] = Query(None, description="Registered user email"),
    db: Session = Depends(get_db),
):
    """Confirm a candidata match so it becomes Puede aplicar for this account."""
    from app.services.match_store import save_confirmation
    from app.services.rup_import import normalize_owner_email

    email = normalize_owner_email(owner_email)
    if not email:
        raise HTTPException(status_code=400, detail="owner_email is required")
    tender = filter_active_dashboard_tenders(
        db.query(Tender).filter(Tender.id == tender_id)
    ).first()
    if tender is None:
        raise HTTPException(status_code=404, detail="Tender not found")
    ids = [str(item).strip() for item in payload.experience_ids if str(item).strip()]
    if not ids:
        raise HTTPException(status_code=400, detail="experience_ids is required")
    saved = save_confirmation(
        db, owner_email=email, tender_id=tender_id, experience_ids=ids
    )
    return {
        "tender_id": str(tender_id),
        "status": "puede_aplicar",
        "experience_ids": sorted(saved),
    }


@router.get("/tenders/{tender_id}", response_model=TenderResponse)
async def get_tender(
    tender_id: UUID,
    company_name: Optional[str] = Query(None, description="Company name for experience matching"),
    db: Session = Depends(get_db),
):
    """Get a single active tender by ID with optional experience matching."""
    tender = filter_active_dashboard_tenders(
        db.query(Tender).filter(Tender.id == tender_id)
    ).first()
    if not tender:
        raise HTTPException(status_code=404, detail="Tender not found")
    
    tender_response = TenderResponse.model_validate(tender)
    
    return tender_response


@router.get("/tenders/{tender_id}/documents", response_model=TenderDocumentListResponse)
async def list_tender_documents(
    tender_id: UUID,
    db: Session = Depends(get_db),
):
    """List downloaded key documents for an active tender."""
    tender = filter_active_dashboard_tenders(
        db.query(Tender).filter(Tender.id == tender_id)
    ).first()
    if not tender:
        raise HTTPException(status_code=404, detail="Tender not found")

    try:
        if ensure_missing_key_documents_for_tender(db, tender):
            db.commit()
    except Exception as exc:
        logger.warning(
            "Missing key document sync failed for tender %s: %s",
            tender.external_id,
            exc,
        )
        db.rollback()

    documents = (
        db.query(TenderDocument)
        .filter(TenderDocument.tender_id == tender_id)
        .order_by(TenderDocument.document_type, TenderDocument.file_name)
        .all()
    )
    visible_documents = [
        document for document in documents if not is_archive_filename(document.file_name)
    ]
    visible_documents = deduplicate_visible_documents(visible_documents)

    return TenderDocumentListResponse(
        items=[TenderDocumentResponse.model_validate(doc) for doc in visible_documents],
        total=len(visible_documents),
    )


@router.get("/tenders/{tender_id}/documents/{document_id}/download")
async def download_tender_document(
    tender_id: UUID,
    document_id: UUID,
    db: Session = Depends(get_db),
):
    """Download a stored tender document file for an active tender."""
    tender = filter_active_dashboard_tenders(
        db.query(Tender).filter(Tender.id == tender_id)
    ).first()
    if not tender:
        raise HTTPException(status_code=404, detail="Tender not found")

    document = (
        db.query(TenderDocument)
        .filter(
            TenderDocument.id == document_id,
            TenderDocument.tender_id == tender_id,
        )
        .first()
    )
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")

    storage = get_document_storage()
    try:
        if not storage.exists(document.file_path):
            raise HTTPException(status_code=404, detail="Document file not found on server")
        return storage.build_download_response(document.file_path, document.file_name)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid document path")
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Document file not found on server")


@router.post(
    "/tenders/{tender_id}/documents/upload",
    response_model=TenderDocumentResponse,
    status_code=201,
)
async def upload_tender_document(
    tender_id: UUID,
    document_type: str = Form(
        ..., description="pliego_condiciones | anexo_tecnico | presupuesto | indicadores_financieros"
    ),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """Upload a missing key document manually (PDF/XLSX)."""
    if not settings.MANUAL_DOCUMENT_UPLOAD_ENABLED:
        raise HTTPException(status_code=503, detail="Manual document upload is disabled")

    tender = filter_active_dashboard_tenders(
        db.query(Tender).filter(Tender.id == tender_id)
    ).first()
    if not tender:
        raise HTTPException(status_code=404, detail="Tender not found")

    try:
        doc_type = validate_document_type(document_type)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    storage = get_document_storage()
    try:
        record = await save_manual_tender_document(db, tender, doc_type, file, storage)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.error(
            "Manual document upload failed for tender %s: %s",
            tender.external_id,
            exc,
            exc_info=True,
        )
        raise HTTPException(status_code=500, detail="Failed to store uploaded document") from exc

    if settings.TENDER_SUMMARY_EXTRACTION_ENABLED:
        try:
            db.expire(tender)
            payload = build_tender_summary(tender)
            persist_tender_summary(db, tender, payload)
        except Exception as exc:
            logger.warning(
                "Summary refresh after manual upload failed for %s: %s",
                tender.external_id,
                exc,
            )

    if settings.TENDER_REQUIREMENTS_EXTRACTION_ENABLED:
        try:
            db.expire(tender)
            requirements_payload = build_tender_requirements(tender)
            persist_tender_requirements(db, tender, requirements_payload)
        except Exception as exc:
            logger.warning(
                "Requirements refresh after manual upload failed for %s: %s",
                tender.external_id,
                exc,
            )

    return TenderDocumentResponse.model_validate(record)


@router.get("/tenders/{tender_id}/summary", response_model=TenderSummaryResponse)
async def get_tender_summary(
    tender_id: UUID,
    refresh: bool = Query(False, description="Recompute summary from stored documents"),
    db: Session = Depends(get_db),
):
    """Return extracted general tender information (US 1.4)."""
    if not settings.TENDER_SUMMARY_EXTRACTION_ENABLED:
        raise HTTPException(status_code=503, detail="Tender summary extraction is disabled")

    tender = filter_active_dashboard_tenders(
        db.query(Tender).filter(Tender.id == tender_id)
    ).first()
    if not tender:
        raise HTTPException(status_code=404, detail="Tender not found")

    cached = None if refresh else db.query(TenderSummary).filter(TenderSummary.tender_id == tender_id).first()
    if cached and cached.summary_json:
        payload = cached.summary_json
        return TenderSummaryResponse(
            tender_id=tender.id,
            contract_kind=payload["contract_kind"],
            contract_kind_label=payload["contract_kind_label"],
            extracted_at=cached.extracted_at,
            fields=[TenderSummaryFieldResponse(**field) for field in payload["fields"]],
            cached=True,
        )

    if not refresh:
        _schedule_tender_detail_read(tender.id)
        kind = detect_contract_kind(tender)
        return TenderSummaryResponse(
            tender_id=tender.id,
            contract_kind=kind.value,
            contract_kind_label=contract_kind_label(kind),
            extracted_at=datetime.utcnow(),
            fields=[
                TenderSummaryFieldResponse(
                    key="lots_groups",
                    label="Lotes o grupos",
                    priority="P1",
                    source="computed",
                    status="unavailable",
                    display_value=_PENDING_READING,
                )
            ],
            cached=False,
        )

    payload = build_tender_summary(tender)
    record = persist_tender_summary(db, tender, payload)
    return TenderSummaryResponse(
        tender_id=tender.id,
        contract_kind=payload["contract_kind"],
        contract_kind_label=payload["contract_kind_label"],
        extracted_at=record.extracted_at,
        fields=[TenderSummaryFieldResponse(**field) for field in payload["fields"]],
        cached=False,
    )


def _requirements_response_from_payload(
    tender: Tender,
    payload: dict,
    *,
    extracted_at: datetime,
    cached: bool,
    capacity=None,
    include_financial_fit: bool = False,
) -> TenderRequirementsResponse:
    shown = present_general_experience_smmlv(
        payload,
        tender_amount=float(tender.amount) if tender.amount is not None else None,
        publication_date=tender.publication_date,
    )
    financial_fit = None
    if include_financial_fit:
        from app.schemas.tender_requirements import FinancialFitResponse
        from app.services.financial_fit import evaluate_financial_fit

        budget = float(tender.amount) if tender.amount is not None else None
        financial_fit = FinancialFitResponse(
            **evaluate_financial_fit(
                shown.get("sections") or [],
                capacity,
                official_budget=budget,
            )
        )
    return TenderRequirementsResponse(
        tender_id=tender.id,
        tender_external_id=tender.external_id,
        extraction_version=payload.get("extraction_version", "1.5.1"),
        extracted_at=extracted_at,
        sections=[
            TenderRequirementSectionResponse(
                key=section["key"],
                title=section["title"],
                status=section["status"],
                items=[TenderRequirementItemResponse(**item) for item in section.get("items", [])],
            )
            for section in shown.get("sections", [])
        ],
        warnings=shown.get("warnings", []),
        cached=cached,
        financial_fit=financial_fit,
    )


def _keep_page_readings(db: Session, tender_id: UUID, payload: dict) -> dict:
    """A full pliego extract must not erase a page reading saved while that extract was running."""
    record = (
        db.query(TenderRequirements).filter(TenderRequirements.tender_id == tender_id).first()
    )
    stored = record.requirements_json if record is not None else None
    if not stored:
        return payload
    if specific_experience_reading_is_final(stored) and not specific_experience_reading_is_final(payload):
        section = next(
            (
                item
                for item in stored.get("sections") or []
                if item.get("key") == "experiencia_especifica"
            ),
            None,
        )
        if section is not None:
            payload = apply_focused_specific_experience_section(
                payload,
                section,
                stored.get("specific_experience_source") or "pages",
            )
    if general_experience_reading_is_final(stored) and not general_experience_reading_is_final(payload):
        section = _general_experience_section(stored)
        if section is not None:
            from app.services.general_experience import apply_focused_general_experience_section

            payload = apply_focused_general_experience_section(
                payload,
                section,
                stored.get("general_experience_source") or "pages",
            )
    return payload


@router.get("/tenders/{tender_id}/requirements", response_model=TenderRequirementsResponse)
async def get_tender_requirements(
    tender_id: UUID,
    refresh: bool = Query(False, description="Recompute requirements from stored documents"),
    owner_email: Optional[str] = Query(None, description="Registered user email"),
    db: Session = Depends(get_db),
):
    """Return extracted participation requirements (US 1.5)."""
    if not settings.TENDER_REQUIREMENTS_EXTRACTION_ENABLED:
        raise HTTPException(status_code=503, detail="Tender requirements extraction is disabled")

    tender = filter_active_dashboard_tenders(
        db.query(Tender).filter(Tender.id == tender_id)
    ).first()
    if not tender:
        raise HTTPException(status_code=404, detail="Tender not found")

    from app.services.rup_import import normalize_owner_email

    email = normalize_owner_email(owner_email)
    capacity = None
    if email:
        from app.models.company_capacity import CompanyCapacity

        capacity = db.query(CompanyCapacity).filter(CompanyCapacity.owner_email == email).first()
    fit_kwargs = {"capacity": capacity, "include_financial_fit": bool(email)}

    if refresh:
        try:
            if ensure_missing_key_documents_for_tender(db, tender):
                db.commit()
                db.refresh(tender)
        except Exception as exc:
            logger.warning(
                "Missing key document sync failed before requirements for tender %s: %s",
                tender.external_id,
                exc,
            )
            db.rollback()

    cached = (
        None
        if refresh
        else db.query(TenderRequirements).filter(TenderRequirements.tender_id == tender_id).first()
    )
    if not refresh and cached and cached.requirements_json:
        payload = cached.requirements_json
        if (
            not general_experience_reading_is_final(payload)
            or not specific_experience_reading_is_final(payload)
            or not financial_requirements_are_saved(payload)
            or pliego_text_needs_reread(payload)
            or financial_thresholds_need_reread(payload)
        ):
            _schedule_tender_detail_read(tender.id)
        return _requirements_response_from_payload(
            tender,
            payload,
            extracted_at=cached.extracted_at,
            cached=True,
            **fit_kwargs,
        )
    if not refresh:
        _schedule_tender_detail_read(tender.id)
        return TenderRequirementsResponse(
            tender_id=tender.id,
            tender_external_id=tender.external_id,
            extraction_version=EXTRACTION_VERSION,
            extracted_at=datetime.utcnow(),
            sections=[],
            warnings=[_PENDING_READING],
            cached=False,
        )
    saved_section = None
    saved_source = None
    saved_specific_section = None
    saved_specific_source = None
    if cached and cached.requirements_json and general_experience_reading_is_final(cached.requirements_json):
        saved_section = _general_experience_section(cached.requirements_json)
        saved_source = cached.requirements_json.get("general_experience_source")
    if cached and cached.requirements_json and specific_experience_reading_is_final(cached.requirements_json):
        saved_specific_section = next(
            (
                section
                for section in cached.requirements_json.get("sections") or []
                if section.get("key") == "experiencia_especifica"
            ),
            None,
        )
        saved_specific_source = cached.requirements_json.get("specific_experience_source")

    if cached and cached.requirements_json:
        cached_version = cached.extraction_version or cached.requirements_json.get(
            "extraction_version"
        )
        payload = cached.requirements_json
        if cached_version == EXTRACTION_VERSION and not requirements_cache_is_stale(
            tender, payload
        ):
            if general_experience_reading_is_final(payload) and specific_experience_reading_is_final(payload):
                return _requirements_response_from_payload(
                    tender,
                    payload,
                    extracted_at=cached.extracted_at,
                    cached=True,
                    **fit_kwargs,
                )
            had_general = general_experience_reading_is_final(payload)
            had_specific = specific_experience_reading_is_final(payload)
            if not had_general:
                payload = refresh_focused_general_experience(db, tender, payload)
            if not specific_experience_reading_is_final(payload):
                payload = refresh_focused_specific_experience(db, tender, payload)
            if general_experience_reading_is_final(payload) != had_general or specific_experience_reading_is_final(
                payload
            ) != had_specific:
                record = persist_tender_requirements(db, tender, payload)
                return _requirements_response_from_payload(
                    tender,
                    payload,
                    extracted_at=record.extracted_at,
                    cached=False,
                    **fit_kwargs,
                )
            return _requirements_response_from_payload(
                tender,
                payload,
                extracted_at=cached.extracted_at,
                cached=True,
                **fit_kwargs,
            )

    if cached and cached.requirements_json and (
        not general_experience_reading_is_final(cached.requirements_json)
        or not specific_experience_reading_is_final(cached.requirements_json)
    ):
        payload = cached.requirements_json
        if not general_experience_reading_is_final(payload):
            payload = refresh_focused_general_experience(db, tender, payload)
        if not specific_experience_reading_is_final(payload):
            payload = refresh_focused_specific_experience(db, tender, payload)
        if general_experience_reading_is_final(payload):
            saved_section = _general_experience_section(payload)
            saved_source = payload.get("general_experience_source")
        if specific_experience_reading_is_final(payload):
            saved_specific_section = next(
                (
                    section
                    for section in payload.get("sections") or []
                    if section.get("key") == "experiencia_especifica"
                ),
                None,
            )
            saved_specific_source = payload.get("specific_experience_source")

    payload = build_tender_requirements(
        tender,
        focused_general_section=saved_section,
        focused_general_source=saved_source,
        focused_specific_section=saved_specific_section,
        focused_specific_source=saved_specific_source,
    )
    payload = _keep_page_readings(db, tender.id, payload)
    record = persist_tender_requirements(db, tender, payload)
    return _requirements_response_from_payload(
        tender,
        payload,
        extracted_at=record.extracted_at,
        cached=False,
        **fit_kwargs,
    )

