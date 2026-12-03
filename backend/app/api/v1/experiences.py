"""Company Experience API endpoints."""
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Query
from sqlalchemy.orm import Session
from typing import List, Optional
from uuid import UUID
import tempfile
import os

from app.core.db import get_db
from app.models.company_capacity import CompanyCapacity
from app.models.company_experience import CompanyExperience
from app.schemas.company_experience import (
    CompanyExperienceCreate,
    CompanyExperienceResponse,
    CompanyExperienceListResponse,
    ActaAssignmentResponse,
    ExcelImportResponse,
    ExperienceContractKindUpdate,
)
from app.services.excel_import import import_experiences_from_excel
from app.services.project_typology import apply_project_typologies, union_typologies
from app.services.rup_contract_kind import (
    RupExperienceKind,
    kind_payload_for_experience,
    parse_stored_contract_kind,
    unspsc_codes_from_stored,
)
from app.services.rup_import import (
    backfill_rup_fields_from_stored_pdf,
    ensure_owner_email_columns,
    ensure_specific_experience_columns,
    normalize_owner_email,
)
from app.services.specific_experience import backfill_objetos_from_stored_actas
from app.services.rup_parser import resolve_contractor_name
from app.core.logging import get_logger

logger = get_logger(__name__)
router = APIRouter()
_contract_kind_column_ready = False
_acta_partidas_column_ready = False


def ensure_contract_kind_column(db: Session) -> None:
    global _contract_kind_column_ready
    if _contract_kind_column_ready:
        return
    from sqlalchemy import text

    db.execute(
        text(
            "ALTER TABLE company_experiences ADD COLUMN IF NOT EXISTS contract_kind VARCHAR(40)"
        )
    )
    db.commit()
    _contract_kind_column_ready = True


def ensure_acta_partidas_column(db: Session) -> None:
    global _acta_partidas_column_ready
    if _acta_partidas_column_ready:
        return
    from sqlalchemy import text

    db.execute(
        text("ALTER TABLE company_experiences ADD COLUMN IF NOT EXISTS acta_partidas TEXT")
    )
    db.commit()
    _acta_partidas_column_ready = True


def _razon_social_for(
    db: Session,
    company_name: Optional[str],
    owner_email: Optional[str] = None,
) -> Optional[str]:
    email = normalize_owner_email(owner_email)
    query = db.query(CompanyCapacity)
    if email:
        query = query.filter(CompanyCapacity.owner_email == email)
    elif company_name:
        query = query.filter(CompanyCapacity.company_name.ilike(company_name.strip()))
    else:
        return None
    row = query.first()
    return row.razon_social if row and row.razon_social else None


def _experience_dict(
    experience: CompanyExperience,
    keywords,
    *,
    razon_social: Optional[str] = None,
) -> dict:
    kind, label = kind_payload_for_experience(
        engineering_area=experience.engineering_area,
        project_description=experience.project_description,
        category=experience.category,
        contract_number=experience.contract_number,
        specific_experience=getattr(experience, "specific_experience", None),
        contract_kind=getattr(experience, "contract_kind", None),
    )
    return {
        "id": experience.id,
        "company_name": experience.company_name,
        "contract_number": experience.contract_number,
        "project_description": experience.project_description,
        "contracting_entity": experience.contracting_entity,
        "contractor_name": resolve_contractor_name(
            stored=getattr(experience, "contractor_name", None),
            description=experience.project_description,
            razon_social=razon_social,
            account_name=experience.company_name,
        ),
        "completion_date": experience.completion_date,
        "start_date": getattr(experience, "start_date", None),
        "partner_code": getattr(experience, "partner_code", None),
        "partner_name": getattr(experience, "partner_name", None),
        "participation_percent": float(experience.participation_percent)
        if getattr(experience, "participation_percent", None) is not None
        else None,
        "contract_amount": float(experience.contract_amount)
        if getattr(experience, "contract_amount", None) is not None
        else None,
        "smmlv_total": float(experience.smmlv_total)
        if getattr(experience, "smmlv_total", None) is not None
        else None,
        "amount": float(experience.amount) if experience.amount else None,
        "amount_smmlv": float(experience.amount_smmlv)
        if getattr(experience, "amount_smmlv", None)
        else None,
        "category": experience.category,
        "engineering_area": experience.engineering_area,
        "contract_kind": kind,
        "contract_kind_label": label,
        "specific_experience": experience.specific_experience,
        "has_acta_partidas": bool((getattr(experience, "acta_partidas", None) or "").strip()),
        "specific_evidence_filename": experience.specific_evidence_filename,
        "project_typologies": apply_project_typologies(experience),
        "unspsc_codes": unspsc_codes_from_stored(
            stored_json=getattr(experience, "unspsc_codes", None),
        ),
        "keywords": keywords,
        "created_at": experience.created_at,
        "updated_at": experience.updated_at,
    }


@router.post("/experiences", response_model=CompanyExperienceResponse, status_code=201)
async def create_experience(
    experience: CompanyExperienceCreate,
    owner_email: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Create a new company experience."""
    from app.services.experience_matching import extract_keywords
    import json

    ensure_owner_email_columns(db)
    
    # Extract keywords
    keywords = extract_keywords(experience.project_description)
    keywords_json = json.dumps(keywords) if keywords else None
    
    payload = experience.model_dump()
    payload.pop("project_typologies", None)
    payload.pop("contract_kind_label", None)
    payload.pop("has_acta_partidas", None)
    payload["owner_email"] = normalize_owner_email(owner_email)
    db_experience = CompanyExperience(
        **payload,
        keywords=keywords_json
    )
    apply_project_typologies(db_experience)
    db.add(db_experience)
    db.commit()
    db.refresh(db_experience)
    return CompanyExperienceResponse.model_validate(
        _experience_dict(
            db_experience,
            json.loads(db_experience.keywords) if db_experience.keywords else None,
            razon_social=_razon_social_for(
                db, db_experience.company_name, db_experience.owner_email
            ),
        )
    )


@router.get("/experiences", response_model=CompanyExperienceListResponse)
async def list_experiences(
    company_name: Optional[str] = Query(None, description="Filter by company name"),
    owner_email: Optional[str] = Query(None, description="Registered user email"),
    limit: int = Query(100, ge=1, le=1000, description="Number of results"),
    offset: int = Query(0, ge=0, description="Offset for pagination"),
    hydrate_rup: bool = Query(
        False,
        description="Re-read the stored RUP PDF to fill UNSPSC/SMMLV on this page only",
    ),
    db: Session = Depends(get_db),
):
    """List company experiences."""
    ensure_specific_experience_columns(db)
    ensure_owner_email_columns(db)
    ensure_contract_kind_column(db)
    ensure_acta_partidas_column(db)
    query = db.query(CompanyExperience)
    email = normalize_owner_email(owner_email)
    if email and company_name:
        from sqlalchemy import and_, or_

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
    elif company_name:
        query = query.filter(CompanyExperience.company_name.ilike(f"%{company_name}%"))
    else:
        return CompanyExperienceListResponse(items=[], total=0, available_typologies=[])
    
    total = query.count()
    if total == 0:
        return CompanyExperienceListResponse(items=[], total=0, available_typologies=[])
    # Handle None completion_date for ordering
    from sqlalchemy import case
    ordered = query.order_by(
        case((CompanyExperience.completion_date.is_(None), 1), else_=0),
        CompanyExperience.completion_date.desc()
    )
    all_experiences = ordered.all()
    # Reading stored actas calls the model and would freeze every other request,
    # including login. It only runs for an explicit hydrate.
    if hydrate_rup:
        page = all_experiences[offset : offset + limit]
        backfill_rup_fields_from_stored_pdf(db, page)
        backfill_objetos_from_stored_actas(db, page)
        from app.services.acta_partidas import backfill_partidas_from_stored_actas

        backfill_partidas_from_stored_actas(db, page)
    dirty = False
    for exp in all_experiences:
        previous = getattr(exp, "project_typologies", None)
        apply_project_typologies(exp)
        if getattr(exp, "project_typologies", None) != previous:
            dirty = True
    if dirty:
        db.commit()
    experiences = all_experiences[offset : offset + limit]
    available_typologies = union_typologies(all_experiences)

    # Parse keywords for response
    import json
    razon_by: dict[str, str] = {}
    names = {exp.company_name for exp in experiences if exp.company_name}
    emails = {getattr(exp, "owner_email", None) for exp in experiences if getattr(exp, "owner_email", None)}
    if emails:
        for row in db.query(CompanyCapacity).filter(CompanyCapacity.owner_email.in_(emails)).all():
            if row.razon_social:
                razon_by[(row.owner_email or "").lower()] = row.razon_social
    elif names:
        for row in db.query(CompanyCapacity).filter(CompanyCapacity.company_name.in_(names)).all():
            if row.razon_social:
                razon_by[(row.company_name or "").lower()] = row.razon_social
    items = []
    for exp in experiences:
        key = (getattr(exp, "owner_email", None) or "").lower() or (exp.company_name or "").lower()
        exp_dict = _experience_dict(
            exp,
            json.loads(exp.keywords) if exp.keywords else None,
            razon_social=razon_by.get(key),
        )
        exp_data = CompanyExperienceResponse.model_validate(exp_dict)
        items.append(exp_data)
    
    return CompanyExperienceListResponse(
        items=items,
        total=total,
        available_typologies=available_typologies,
    )


@router.get("/experiences/{experience_id}", response_model=CompanyExperienceResponse)
async def get_experience(
    experience_id: UUID,
    db: Session = Depends(get_db),
):
    """Get a single experience by ID."""
    experience = db.query(CompanyExperience).filter(CompanyExperience.id == experience_id).first()
    if not experience:
        raise HTTPException(status_code=404, detail="Experience not found")
    
    import json
    exp_dict = _experience_dict(
        experience,
        json.loads(experience.keywords) if experience.keywords else None,
        razon_social=_razon_social_for(
            db, experience.company_name, getattr(experience, "owner_email", None)
        ),
    )
    response_data = CompanyExperienceResponse.model_validate(exp_dict)
    return response_data


@router.patch(
    "/experiences/{experience_id}/contract-kind",
    response_model=CompanyExperienceResponse,
)
async def update_experience_contract_kind(
    experience_id: UUID,
    payload: ExperienceContractKindUpdate,
    db: Session = Depends(get_db),
):
    """Save the contract type chosen by the user for one experience."""
    from datetime import datetime
    import json

    ensure_contract_kind_column(db)
    experience = db.query(CompanyExperience).filter(CompanyExperience.id == experience_id).first()
    if not experience:
        raise HTTPException(status_code=404, detail="Experience not found")

    raw = (payload.contract_kind or "").strip().lower()
    if not raw or raw == RupExperienceKind.DESCONOCIDO.value:
        experience.contract_kind = None
    else:
        chosen = parse_stored_contract_kind(raw)
        if chosen is None or chosen == RupExperienceKind.DESCONOCIDO:
            raise HTTPException(status_code=400, detail="El tipo de contrato no es válido.")
        experience.contract_kind = chosen.value
    experience.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(experience)
    return CompanyExperienceResponse.model_validate(
        _experience_dict(
            experience,
            json.loads(experience.keywords) if experience.keywords else None,
            razon_social=_razon_social_for(
                db, experience.company_name, getattr(experience, "owner_email", None)
            ),
        )
    )


def _account_experiences(db: Session, company_name: Optional[str], owner_email: Optional[str]):
    from sqlalchemy import and_, or_

    ensure_specific_experience_columns(db)
    ensure_owner_email_columns(db)
    ensure_contract_kind_column(db)
    ensure_acta_partidas_column(db)
    query = db.query(CompanyExperience)
    email = normalize_owner_email(owner_email)
    name = (company_name or "").strip()
    if email and name:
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
    elif name:
        query = query.filter(CompanyExperience.company_name.ilike(f"%{name}%"))
    else:
        return []
    return query.all()


def _store_acta_on_experience(db: Session, experience: CompanyExperience, filename: str, content: bytes, objeto: Optional[str]):
    import json
    from datetime import datetime

    from app.services.document_storage import get_document_storage
    from app.services.experience_matching import extract_keywords
    from app.services.project_typology import apply_project_typologies
    from app.services.rup_contract_kind import apply_kind_from_specific_experience
    from app.services.rup_import import persist_pdf_bytes, slugify_company

    storage = get_document_storage()
    slug = slugify_company(experience.company_name or "empresa")
    object_key = f"rup/{slug}/experiences/{experience.id}/acta.pdf"
    persist_pdf_bytes(storage, object_key=object_key, content=content)
    experience.specific_evidence_filename = filename[:255]
    experience.specific_evidence_key = object_key[:500]
    experience.specific_experience = objeto
    experience.acta_partidas = None
    if objeto:
        apply_kind_from_specific_experience(experience, objeto)
        apply_project_typologies(experience)
        keywords = extract_keywords(objeto)
        if keywords:
            experience.keywords = json.dumps(keywords)
    experience.updated_at = datetime.utcnow()
    db.commit()


@router.post("/experiences/actas", response_model=ActaAssignmentResponse)
async def assign_acta_by_contract_number(
    file: UploadFile = File(..., description="Acta o certificado de un contrato, en PDF"),
    company_name: Optional[str] = Query(None),
    owner_email: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Read one acta and store it on the matching RUP row."""
    import asyncio

    from app.config import settings
    from app.services.acta_assignment import (
        extract_contract_number_from_filename,
        match_contract_rows,
        match_rows_by_document_name,
        match_rows_by_entity_and_value,
        read_acta_identity,
    )

    filename = (file.filename or "").strip()
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Sube cada acta en PDF.")
    content = await file.read()
    max_bytes = min(getattr(settings, "RUP_UPLOAD_MAX_BYTES", 26_214_400), 26_214_400)
    if len(content) > max_bytes:
        raise HTTPException(status_code=413, detail="El archivo supera el tamaño máximo (25 MB).")
    if not content:
        raise HTTPException(status_code=400, detail="El archivo está vacío.")

    rows = _account_experiences(db, company_name, owner_email)
    if not rows:
        raise HTTPException(
            status_code=400,
            detail="Primero carga el RUP para tener los contratos a los que asignar las actas.",
        )
    # Drop the read lock before the slow PDF read so the rest of the API keeps answering.
    db.commit()

    identity = await asyncio.to_thread(read_acta_identity, content)
    filename_number = extract_contract_number_from_filename(filename)
    pdf_number = identity.contract_number
    pdf_match = match_contract_rows(rows, pdf_number) if pdf_number else None
    file_match = (
        match_contract_rows(rows, filename_number)
        if filename_number and filename_number != pdf_number
        else None
    )
    if pdf_match and pdf_match.status in {"assigned", "ambiguous"}:
        match, used_number = pdf_match, pdf_number
    elif file_match and file_match.status in {"assigned", "ambiguous"}:
        match, used_number = file_match, filename_number
    else:
        value_match = match_rows_by_entity_and_value(rows, identity)
        name_match = match_rows_by_document_name(rows, filename, identity)
        if value_match.status == "assigned":
            match = value_match
        elif name_match.status == "assigned":
            match = name_match
        elif name_match.status == "ambiguous":
            match = name_match
        else:
            match = value_match
        used_number = None
        if match.status == "assigned":
            used_number = (getattr(match.rows[0], "contract_number", None) or "").strip() or None

    if match.status != "assigned":
        detail = match.detail
        if used_number and match.status == "unmatched":
            detail = f"Se leyó el contrato {used_number}. {detail}"
        elif match.status == "unmatched" and not used_number and not identity.entity:
            detail = "No se leyó la entidad ni un número de contrato que coincida con el RUP."
        return ActaAssignmentResponse(
            filename=filename,
            status=match.status,
            contract_number=used_number,
            object_text=identity.object_text,
            detail=detail,
        )

    try:
        for experience in match.rows:
            _store_acta_on_experience(db, experience, filename, content, identity.object_text)
    except Exception as exc:
        logger.exception("Failed to store assigned acta %s", filename)
        raise HTTPException(
            status_code=500,
            detail="No se pudo guardar el acta en el contrato.",
        ) from exc

    numbers = []
    for experience in match.rows:
        label = (experience.contract_number or "").strip()
        if label and label not in numbers:
            numbers.append(label)
    detail = "Acta guardada en " + ", ".join(numbers)
    if match.reason == "name":
        detail += ". Se cruzó por el nombre del archivo."
    elif match.reason == "entity_value":
        detail += ". Se cruzó por la entidad y el valor."
    if not identity.object_text:
        detail += ". No se leyó el objeto."
    return ActaAssignmentResponse(
        filename=filename,
        status="assigned",
        contract_number=used_number,
        object_text=identity.object_text,
        matched_contract_numbers=numbers,
        detail=detail,
    )


@router.post(
    "/experiences/{experience_id}/specific-evidence",
    response_model=CompanyExperienceResponse,
)
async def upload_specific_evidence(
    experience_id: UUID,
    file: UploadFile = File(..., description="Certificado o acta de finalización en PDF"),
    db: Session = Depends(get_db),
):
    """Attach the certificate or completion acta that states the specific experience."""
    import json
    from datetime import datetime

    from app.config import settings
    from app.services.document_storage import get_document_storage
    from app.services.experience_matching import extract_keywords
    from app.services.rup_import import (
        ensure_specific_experience_columns,
        persist_pdf_bytes,
        slugify_company,
    )
    from app.services.project_typology import apply_project_typologies
    from app.services.rup_contract_kind import apply_kind_from_specific_experience
    from app.services.acta_partidas import extract_acta_partidas_from_pdf_bytes
    from app.services.specific_experience import extract_specific_experience_from_pdf_bytes

    ensure_specific_experience_columns(db)
    ensure_acta_partidas_column(db)
    experience = db.query(CompanyExperience).filter(CompanyExperience.id == experience_id).first()
    if not experience:
        raise HTTPException(status_code=404, detail="Experience not found")

    filename = (file.filename or "").strip()
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(
            status_code=400,
            detail="Sube el certificado o el acta de finalización en PDF.",
        )

    import asyncio

    content = await file.read()
    max_bytes = min(getattr(settings, "RUP_UPLOAD_MAX_BYTES", 26_214_400), 26_214_400)
    if len(content) > max_bytes:
        raise HTTPException(status_code=413, detail="El archivo supera el tamaño máximo (25 MB).")
    if not content:
        raise HTTPException(status_code=400, detail="El archivo está vacío.")

    storage = get_document_storage()
    slug = slugify_company(experience.company_name or "empresa")
    object_key = f"rup/{slug}/experiences/{experience.id}/acta.pdf"
    try:
        persist_pdf_bytes(storage, object_key=object_key, content=content)
    except Exception as exc:
        logger.exception("Failed to store specific evidence for %s", experience_id)
        raise HTTPException(
            status_code=500,
            detail="No se pudo guardar el certificado o el acta.",
        ) from exc

    experience.specific_evidence_filename = filename[:255]
    experience.specific_evidence_key = object_key[:500]
    # The column shows this acta only. Drop the previous object before the slow read.
    experience.specific_experience = None
    experience.acta_partidas = None
    experience.updated_at = datetime.utcnow()
    db.commit()

    extracted = await asyncio.to_thread(extract_specific_experience_from_pdf_bytes, content)
    partidas = await asyncio.to_thread(
        extract_acta_partidas_from_pdf_bytes, content, extracted
    )
    if partidas:
        experience.acta_partidas = partidas
    if extracted:
        experience.specific_experience = extracted
        apply_kind_from_specific_experience(experience, extracted)
        apply_project_typologies(experience)
        keywords = extract_keywords(extracted)
        experience.keywords = json.dumps(keywords) if keywords else experience.keywords
        experience.updated_at = datetime.utcnow()
        db.commit()
    elif partidas:
        experience.updated_at = datetime.utcnow()
        db.commit()
    else:
        logger.warning(
            "Acta saved without objeto for experience %s file=%s bytes=%s",
            experience_id,
            filename,
            len(content),
        )
    db.refresh(experience)
    return CompanyExperienceResponse.model_validate(
        _experience_dict(
            experience,
            json.loads(experience.keywords) if experience.keywords else None,
            razon_social=_razon_social_for(
                db, experience.company_name, getattr(experience, "owner_email", None)
            ),
        )
    )


@router.post("/experiences/import", response_model=ExcelImportResponse)
async def import_experiences(
    file: UploadFile = File(..., description="Excel file with company experiences"),
    company_name: str = Query("BEC", description="Company name (defaults to BEC)"),
    owner_email: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Import company experiences from Excel file.
    
    Expected columns:
    - EMPRESA
    - CONTRATO No.
    - OBRA (required)
    - ENTIDAD CONTRATANTE
    - FECHA FINALIZACIÓN
    - VALOR ACTUAL
    - CATEGORÍA
    - ÁREA DE LA INGENIERÍA CIVIL
    """
    # Validate file type
    if not file.filename.endswith(('.xlsx', '.xls')):
        raise HTTPException(status_code=400, detail="File must be an Excel file (.xlsx or .xls)")
    
    # Save uploaded file to temporary location
    with tempfile.NamedTemporaryFile(delete=False, suffix='.xlsx') as tmp_file:
        try:
            # Read file content
            content = await file.read()
            tmp_file.write(content)
            tmp_file_path = tmp_file.name
            
            # Import experiences
            imported, errors = import_experiences_from_excel(
                tmp_file_path,
                company_name,
                owner_email=normalize_owner_email(owner_email),
            )
            
            if errors:
                message = f"Imported {imported} experiences with {len(errors)} errors"
            else:
                message = f"Successfully imported {imported} experiences"
            
            return ExcelImportResponse(
                imported=imported,
                errors=errors,
                message=message
            )
        
        finally:
            # Clean up temporary file
            if os.path.exists(tmp_file_path):
                os.unlink(tmp_file_path)


@router.delete("/experiences/{experience_id}", status_code=204)
async def delete_experience(
    experience_id: UUID,
    db: Session = Depends(get_db),
):
    """Delete an experience."""
    experience = db.query(CompanyExperience).filter(CompanyExperience.id == experience_id).first()
    if not experience:
        raise HTTPException(status_code=404, detail="Experience not found")
    
    db.delete(experience)
    db.commit()
    return None

