"""SECOP API client using Socrata."""
import requests
from datetime import datetime, timedelta
from typing import List, Optional
from pydantic import BaseModel
from app.config import settings
from app.core.logging import get_logger
from app.services.secop_filters import (
    ESTADO_APERTURA_ABIERTO,
    ESTADO_PUBLICADO,
    MODALITY_CONCURSO_MERITOS_ABIERTO,
    MODALITY_LICITACION_OBRA_PUBLICA,
    is_dashboard_active_tender,
    should_ingest_concurso_meritos,
)

logger = get_logger(__name__)


class SecopTenderDTO(BaseModel):
    """DTO for SECOP tender data."""
    external_id: str
    reference: Optional[str] = None
    portfolio_id: Optional[str] = None
    entity_name: str
    object_text: str
    current_phase: Optional[str] = None
    department: Optional[str] = None
    municipality: Optional[str] = None
    amount: Optional[float] = None
    publication_date: Optional[datetime] = None
    closing_date: Optional[datetime] = None
    state: str
    apertura_estado: Optional[str] = None  # Estado de apertura: "Abierto" o "Cerrado"
    process_url: str
    contract_type: Optional[str] = None  # Tipo de contrato
    contract_modality: Optional[str] = None  # Modalidad de contratación
    unspsc_code: Optional[str] = None
    source: str


def _map_secop_row_to_dto(item: dict) -> Optional[SecopTenderDTO]:
    """Map a raw SECOP II API row to SecopTenderDTO."""
    try:
        pub_date = None
        if "fecha_de_publicacion_del" in item and item["fecha_de_publicacion_del"]:
            try:
                date_str = str(item["fecha_de_publicacion_del"])
                if "T" in date_str:
                    pub_date = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
                else:
                    pub_date = datetime.fromisoformat(date_str)
            except Exception as exc:
                logger.debug("Error parsing publication date: %s", exc)

        closing_date = None
        if "fecha_de_recepcion_de" in item and item["fecha_de_recepcion_de"]:
            try:
                date_str = str(item["fecha_de_recepcion_de"])
                if "T" in date_str:
                    closing_date = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
                else:
                    closing_date = datetime.fromisoformat(date_str)
            except Exception as exc:
                logger.debug("Error parsing fecha_de_recepcion_de: %s", exc)

        if not closing_date and "fecha_de_apertura_de_respuesta" in item and item["fecha_de_apertura_de_respuesta"]:
            try:
                date_str = str(item["fecha_de_apertura_de_respuesta"])
                if "T" in date_str:
                    closing_date = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
                else:
                    closing_date = datetime.fromisoformat(date_str)
            except Exception as exc:
                logger.debug("Error parsing fecha_de_apertura_de_respuesta: %s", exc)

        if not closing_date and "fecha_de_ultima_publicaci" in item and item["fecha_de_ultima_publicaci"]:
            try:
                date_str = str(item["fecha_de_ultima_publicaci"])
                if "T" in date_str:
                    ultima_publicacion = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
                    if pub_date and ultima_publicacion.date() != pub_date.date():
                        closing_date = ultima_publicacion
            except Exception as exc:
                logger.debug("Error parsing fecha_de_ultima_publicaci: %s", exc)

        if not closing_date and pub_date and "duracion" in item and item["duracion"]:
            try:
                duracion = int(item["duracion"])
                unidad_duracion = item.get("unidad_de_duracion", "").lower()
                if ("día" in unidad_duracion or "dia" in unidad_duracion) and duracion <= 90:
                    closing_date = pub_date + timedelta(days=duracion)
            except (ValueError, TypeError):
                pass

        amount = None
        if "precio_base" in item and item.get("precio_base"):
            try:
                amount = float(item["precio_base"])
            except (TypeError, ValueError):
                pass

        if (not amount or amount == 0) and "valor_total_adjudicacion" in item:
            try:
                adj_value = float(item["valor_total_adjudicacion"])
                if adj_value > 0:
                    amount = adj_value
            except (TypeError, ValueError):
                pass

        process_url = ""
        if "urlproceso" in item:
            url_data = item["urlproceso"]
            if isinstance(url_data, dict) and "url" in url_data:
                process_url = url_data["url"]
            elif isinstance(url_data, str):
                process_url = url_data

        object_text = ""
        if "descripci_n_del_procedimiento" in item and item["descripci_n_del_procedimiento"]:
            object_text = str(item["descripci_n_del_procedimiento"])
        elif "nombre_del_procedimiento" in item and item["nombre_del_procedimiento"]:
            object_text = str(item["nombre_del_procedimiento"])

        state = "Unknown"
        if "estado_del_procedimiento" in item and item["estado_del_procedimiento"]:
            state = str(item["estado_del_procedimiento"])
        elif "estado_resumen" in item and item["estado_resumen"]:
            state = str(item["estado_resumen"])

        apertura_estado = None
        if "estado_de_apertura_del_proceso" in item and item["estado_de_apertura_del_proceso"]:
            apertura_estado = str(item["estado_de_apertura_del_proceso"])

        contract_type = item.get("tipo_de_contrato")
        contract_modality = item.get("modalidad_de_contratacion")

        cat_code = str(item.get("codigo_principal_de_categoria", "")).strip()
        unspsc_numeric = None
        if cat_code:
            unspsc_numeric = cat_code.split(".")[-1] if "." in cat_code else cat_code

        tender_dto = SecopTenderDTO(
            external_id=str(item.get("id_del_proceso", "")),
            reference=item.get("referencia_del_proceso"),
            portfolio_id=item.get("id_del_portafolio"),
            entity_name=str(item.get("entidad", "Unknown")),
            object_text=object_text,
            current_phase=item.get("fase"),
            department=item.get("departamento_entidad"),
            municipality=item.get("ciudad_entidad"),
            amount=amount,
            publication_date=pub_date,
            closing_date=closing_date,
            state=state,
            apertura_estado=apertura_estado,
            process_url=process_url,
            contract_type=str(contract_type) if contract_type else None,
            contract_modality=str(contract_modality) if contract_modality else None,
            unspsc_code=unspsc_numeric,
            source="SECOP_II",
        )

        if tender_dto.external_id and tender_dto.entity_name:
            return tender_dto
    except Exception as exc:
        logger.warning("Error parsing tender item: %s", exc)
    return None


def fetch_tenders_by_external_ids(external_ids: List[str]) -> List[SecopTenderDTO]:
    """
    Fetch current SECOP rows for known process IDs (any estado).

    Used to refresh estado, apertura and dates for tenders already stored locally.
    """
    if not settings.SECOP_DATASET_ID or not external_ids:
        return []

    base_url = f"{settings.SECOP_BASE_URL}/{settings.SECOP_DATASET_ID}.json"
    headers = {}
    if settings.SECOP_APP_TOKEN:
        headers["X-App-Token"] = settings.SECOP_APP_TOKEN

    tenders: List[SecopTenderDTO] = []
    chunk_size = 40

    for offset in range(0, len(external_ids), chunk_size):
        chunk = external_ids[offset : offset + chunk_size]
        quoted_ids = ",".join(
            "'" + external_id.replace("'", "''") + "'" for external_id in chunk
        )
        params = {
            "$limit": len(chunk),
            "$where": f"id_del_proceso in ({quoted_ids})",
        }
        try:
            response = requests.get(base_url, params=params, headers=headers, timeout=45)
            response.raise_for_status()
            for item in response.json():
                dto = _map_secop_row_to_dto(item)
                if dto:
                    tenders.append(dto)
        except requests.RequestException as exc:
            logger.warning("SECOP refresh batch failed for %s ids: %s", len(chunk), exc)

    logger.info("Refreshed %s/%s tenders from SECOP by external_id", len(tenders), len(external_ids))
    return tenders


def fetch_portfolio_id_for_external_id(external_id: str) -> Optional[str]:
    """Look up id_del_portafolio for a tender external id."""
    if not settings.SECOP_DATASET_ID or not external_id:
        return None

    base_url = f"{settings.SECOP_BASE_URL}/{settings.SECOP_DATASET_ID}.json"
    safe_id = external_id.replace("'", "''")
    params = {
        "$limit": 1,
        "$where": f"id_del_proceso='{safe_id}'",
        "$select": "id_del_portafolio",
    }
    headers = {}
    if settings.SECOP_APP_TOKEN:
        headers["X-App-Token"] = settings.SECOP_APP_TOKEN

    try:
        response = requests.get(base_url, params=params, headers=headers, timeout=30)
        response.raise_for_status()
        rows = response.json()
        if rows:
            return rows[0].get("id_del_portafolio")
    except requests.RequestException as exc:
        logger.warning("Could not fetch portfolio_id for %s: %s", external_id, exc)
    return None


def build_location(
    department: Optional[str],
    municipality: Optional[str],
) -> Optional[str]:
    """Combine department and municipality into a single location string."""
    parts = [p for p in (department, municipality) if p]
    return ", ".join(parts) if parts else None


def fetch_recent_tenders(
    since_timestamp: Optional[datetime] = None,
    keyword_filter: Optional[str] = None,
    department_filter: Optional[str] = None,
    min_amount: Optional[float] = None,
    max_amount: Optional[float] = None,
    unspsc_code: Optional[str] = None,
    contract_modality: Optional[str] = None,
    estado: Optional[str] = None,
    apertura_estado: Optional[str] = None,
) -> List[SecopTenderDTO]:
    """
    Fetch recent tenders from SECOP dataset via Socrata API.
    
    Args:
        since_timestamp: When set, only keep tenders published after this timestamp.
            None keeps every row the query returns, including processes published
            months ago that are still open.
        keyword_filter: Optional keyword to search in object text (e.g., "interventoría", "vial")
        department_filter: Optional department name to filter by
        min_amount: Optional minimum amount filter
        max_amount: Optional maximum amount filter
        unspsc_code: Optional UNSPSC code to filter by (e.g., "81101500" for civil engineering)
        contract_modality: Optional modalidad de contratación (e.g. "Concurso de méritos abierto")
        estado: Optional estado del procedimiento (e.g. "Publicado")
        apertura_estado: Optional estado de apertura (e.g. "Abierto")
        
    Returns:
        List of SecopTenderDTO objects
    """
    if not settings.SECOP_DATASET_ID:
        logger.warning("SECOP_DATASET_ID not configured, skipping fetch")
        return []
    
    base_url = f"{settings.SECOP_BASE_URL}/{settings.SECOP_DATASET_ID}.json"
    tenders = []
    limit = 1000
    offset = 0
    max_pages = 50  # Increased to fetch more pages and cover 60 days
    page_count = 0
    
    # Format timestamp for Socrata query (YYYY-MM-DD format)
    # Handle None case (when no date filter is provided)
    since_date = since_timestamp.strftime("%Y-%m-%d") if since_timestamp else None
    
    while page_count < max_pages:
        page_count += 1
        try:
            params = {
                "$limit": limit,
                "$offset": offset,
                "$order": "fecha_de_publicacion_del DESC",
            }
            
            # Filter by publication date using Socrata $where clause
            # Note: SECOP API may not apply date filters correctly, so we filter in memory
            # We only use UNSPSC filter in the query, then filter by date in memory
            where_clauses = []
            
            if contract_modality:
                safe_modality = contract_modality.replace("'", "''")
                where_clauses.append(f"modalidad_de_contratacion = '{safe_modality}'")

            if estado:
                safe_estado = estado.replace("'", "''")
                where_clauses.append(f"estado_del_procedimiento = '{safe_estado}'")

            if apertura_estado:
                safe_apertura = apertura_estado.replace("'", "''")
                where_clauses.append(f"estado_de_apertura_del_proceso = '{safe_apertura}'")

            # UNSPSC code filter (only for Concurso de méritos abierto)
            if unspsc_code:
                # Format: V1.81101500 or just 81101500
                where_clauses.append(f"codigo_principal_de_categoria LIKE '%{unspsc_code}%'")
            
            # Department filter
            if department_filter:
                where_clauses.append(f"departamento_entidad LIKE '%{department_filter}%'")
            
            # Note: We don't use date filter in $where because SECOP API may not apply it correctly
            # Instead, we filter by date in memory after fetching
            
            if where_clauses:
                params["$where"] = " AND ".join(where_clauses)
            
            # Add app token if configured
            headers = {}
            if settings.SECOP_APP_TOKEN:
                headers["X-App-Token"] = settings.SECOP_APP_TOKEN
            
            response = requests.get(base_url, params=params, headers=headers, timeout=30)
            
            # Check for 403 errors (common with restricted datasets)
            if response.status_code == 403:
                logger.warning("403 Forbidden - dataset may require app token or have query restrictions")
                logger.info("Fetching without filters and will filter in memory...")
                # Try simpler query
                simple_params = {"$limit": min(limit, 100)}
                response = requests.get(base_url, params=simple_params, headers=headers, timeout=30)
                if response.status_code != 200:
                    logger.error(f"Even simple query failed with {response.status_code}")
                    break
            
            response.raise_for_status()
            raw_data = response.json()
            
            if not raw_data:
                break
            
            # Filter by date in memory (since $where may be restricted)
            filtered_data = []
            oldest_date_in_batch = None
            newest_date_in_batch = None  # Track newest date to verify we're getting recent data
            
            for item in raw_data:
                try:
                    item_date = None
                    has_date = False
                    
                    if "fecha_de_publicacion_del" in item and item["fecha_de_publicacion_del"]:
                        date_str = str(item["fecha_de_publicacion_del"])
                        if "T" in date_str:
                            item_date = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
                        else:
                            item_date = datetime.fromisoformat(date_str)
                        has_date = True
                        
                        # Track oldest and newest dates in this batch
                        if oldest_date_in_batch is None or item_date < oldest_date_in_batch:
                            oldest_date_in_batch = item_date
                        if newest_date_in_batch is None or item_date > newest_date_in_batch:
                            newest_date_in_batch = item_date
                    
                    # Filter by date in memory (since we don't use date filter in $where)
                    # Always require date to be >= since_timestamp when since_timestamp is provided
                    if has_date:
                        if since_timestamp:
                            if item_date < since_timestamp:
                                include_item = False
                            else:
                                include_item = True
                        else:
                            # No date filter, include all
                            include_item = True
                    elif unspsc_code:
                        # Include items without dates when filtering by UNSPSC (will be filtered later)
                        include_item = True
                    else:
                        # Skip items without dates if no UNSPSC filter and date is required
                        include_item = False if since_timestamp else True
                    
                    if include_item:
                            # Apply additional filters
                            if keyword_filter:
                                object_text = str(item.get("descripci_n_del_procedimiento", "") + " " + 
                                                 item.get("nombre_del_procedimiento", "")).lower()
                                if keyword_filter.lower() not in object_text:
                                    continue
                            
                            if department_filter:
                                dept = str(item.get("departamento_entidad", "")).lower()
                                if department_filter.lower() not in dept:
                                    continue
                            
                            if min_amount is not None:
                                amount = item.get("precio_base", 0) or item.get("valor_total_adjudicacion", 0) or 0
                                try:
                                    amount = float(amount)
                                    if amount < min_amount:
                                        continue
                                except:
                                    pass
                            
                            if max_amount is not None:
                                amount = item.get("precio_base", 0) or item.get("valor_total_adjudicacion", 0) or 0
                                try:
                                    amount = float(amount)
                                    if amount > max_amount:
                                        continue
                                except:
                                    pass
                            
                            # Filter by UNSPSC code
                            if unspsc_code:
                                # Check in codigo_principal_de_categoria
                                cat_code = str(item.get("codigo_principal_de_categoria", "")).strip()
                                # UNSPSC codes in SECOP II are in format like "V1.81101500"
                                # Check if the code appears anywhere in the category code
                                if unspsc_code in cat_code or cat_code.endswith(unspsc_code):
                                    # Match found
                                    pass
                                elif "." in cat_code:
                                    # Format is "V1.81101500" - extract the numeric part
                                    numeric_part = cat_code.split(".")[-1] if "." in cat_code else cat_code
                                    if numeric_part == unspsc_code or numeric_part.endswith(unspsc_code):
                                        # Match found
                                        pass
                                    else:
                                        continue
                                else:
                                    # No match
                                    continue
                            
                            filtered_data.append(item)
                except:
                    # If date parsing fails, still try to apply filters if provided
                    should_include = True
                    
                    # Check UNSPSC filter even without date
                    if unspsc_code:
                        cat_code = str(item.get("codigo_principal_de_categoria", "")).strip()
                        if unspsc_code in cat_code or cat_code.endswith(unspsc_code):
                            pass  # Match found
                        elif "." in cat_code:
                            numeric_part = cat_code.split(".")[-1] if "." in cat_code else cat_code
                            if numeric_part == unspsc_code or numeric_part.endswith(unspsc_code):
                                pass  # Match found
                            else:
                                should_include = False
                        else:
                            should_include = False
                    
                    # Check keyword filter
                    if should_include and keyword_filter:
                        object_text = str(item.get("descripci_n_del_procedimiento", "") + " " + 
                                         item.get("nombre_del_procedimiento", "")).lower()
                        if keyword_filter.lower() not in object_text:
                            should_include = False
                    
                    if should_include:
                        filtered_data.append(item)
            
            data = filtered_data
            
            # Log date range for this batch
            if newest_date_in_batch and oldest_date_in_batch:
                logger.debug(f"📅 Batch {page_count}: newest={newest_date_in_batch.strftime('%Y-%m-%d')}, oldest={oldest_date_in_batch.strftime('%Y-%m-%d')}, filtered={len(data)} items")
            
            # SECOP orders by fecha_de_publicacion_del DESC (newest first).
            # With a publication window, stop once the page is older than that window.
            # Without one, the $where already limits the set (for example Publicado + Abierto),
            # so a short page is the end of the result.
            should_stop = False

            if since_timestamp is None:
                should_stop = len(raw_data) < limit
            elif oldest_date_in_batch and newest_date_in_batch:
                # If newest date is still recent, continue (might be more pages with even newer data)
                if newest_date_in_batch >= since_timestamp:
                    # Still getting recent data, continue pagination
                    logger.debug(f"Batch {page_count}: newest={newest_date_in_batch.strftime('%Y-%m-%d')} is recent, continuing...")
                    should_stop = False
                elif oldest_date_in_batch < since_timestamp - timedelta(days=1):
                    # Oldest date is more than 1 day older than threshold, likely past the range
                    logger.info(f"Reached data older than threshold (oldest: {oldest_date_in_batch.strftime('%Y-%m-%d')} < {since_timestamp.strftime('%Y-%m-%d')}), stopping pagination")
                    should_stop = True
                else:
                    # Mixed dates - continue to be safe
                    logger.debug(f"Batch {page_count}: mixed dates (newest: {newest_date_in_batch.strftime('%Y-%m-%d')}, oldest: {oldest_date_in_batch.strftime('%Y-%m-%d')}), continuing...")
                    should_stop = False
            elif len(data) == 0 and len(raw_data) < limit:
                # No more pages and no matching data
                logger.info("No more pages and no matching data found")
                should_stop = True
            
            # Only stop if we got fewer results AND we've reached dates older than threshold
            # Don't stop just because we got fewer results - there might be more recent data
            if since_timestamp is not None and len(raw_data) < limit:
                logger.info(f"Got fewer results than limit ({len(raw_data)} < {limit})")
                if oldest_date_in_batch:
                    if oldest_date_in_batch < since_timestamp:
                        logger.info(f"Last page reached and oldest date ({oldest_date_in_batch}) is older than threshold ({since_timestamp}), stopping")
                        should_stop = True
                    else:
                        logger.warning(f"Last page reached but oldest date ({oldest_date_in_batch}) is still recent (>= {since_timestamp}). SECOP API may be limiting results. Continuing to check for more pages...")
                        # Continue to next page to see if there's more data
                else:
                    # No dates in batch, but got fewer results - might be last page
                    logger.info("Last page reached (no dates in batch to verify)")
                    should_stop = True
            
            # Map SECOP II fields to our DTO (even if empty, to continue pagination if needed)
            # Field mappings based on actual SECOP II dataset structure
            for item in data:
                tender_dto = _map_secop_row_to_dto(item)
                if not tender_dto:
                    continue
                if apertura_estado and tender_dto.apertura_estado != apertura_estado:
                    continue
                tenders.append(tender_dto)
            
            # Check if we should stop pagination
            if should_stop:
                break
            
            # Check if we got fewer results than limit (last page)
            # But only stop if we've also verified we're past the date threshold
            if since_timestamp is not None and len(raw_data) < limit:
                if oldest_date_in_batch and oldest_date_in_batch < since_timestamp:
                    logger.info(f"Reached last page of data and oldest date ({oldest_date_in_batch}) is older than threshold ({since_timestamp})")
                    break
                elif newest_date_in_batch and newest_date_in_batch >= since_timestamp:
                    # We got fewer results but still have recent dates - might be more pages
                    logger.warning(f"Got fewer results ({len(raw_data)}) but newest date ({newest_date_in_batch}) is still recent. SECOP might have pagination limits. Continuing...")
                    # Continue to next page to check
                else:
                    logger.info("Reached last page of data")
                    break
            
            offset += limit
            
            # Safety check
            if page_count >= max_pages:
                logger.info(f"Reached maximum page limit ({max_pages}), stopping pagination")
                break
            
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 403:
                logger.warning("403 Forbidden - dataset may require app token or have query restrictions")
                logger.info("Attempting to fetch without date filter as fallback...")
                # Try without date filter as fallback
                params_fallback = {
                    "$limit": min(limit, 100),  # Smaller limit for fallback
                    "$offset": offset,
                    "$order": "fecha_de_publicacion_del DESC",
                }
                try:
                    response = requests.get(base_url, params=params_fallback, headers=headers, timeout=30)
                    response.raise_for_status()
                    data = response.json()
                    if since_timestamp is not None:
                        data = [
                            item for item in data
                            if item.get("fecha_de_publicacion_del") and
                            datetime.fromisoformat(str(item["fecha_de_publicacion_del"]).replace("Z", "+00:00")) >= since_timestamp
                        ]
                    if not data:
                        logger.info("No data found after filtering, stopping pagination")
                        break
                except:
                    logger.error(f"Fallback also failed: {e}")
                    break
            else:
                logger.error(f"HTTP error fetching from SECOP API: {e}")
                break
        except requests.exceptions.RequestException as e:
            logger.error(f"Error fetching from SECOP API: {e}")
            break
        except Exception as e:
            logger.error(f"Unexpected error in fetch_recent_tenders: {e}")
            break
    
    logger.info(f"Fetched {len(tenders)} tenders from SECOP")
    return tenders


def fetch_mvp_secop_tenders() -> List[SecopTenderDTO]:
    """
    Fetch every open MVP opportunity from SECOP (US 1.12):
    - Concurso de méritos abierto + Publicado + Abierto, filtered by tipo
      Interventoría / Consultoría de infra (UNSPSC is OR, not required)
    - Licitación pública Obra Publica + Publicado + apertura Abierto

    Publication date does not limit this fetch. A process that is still
    Publicado and Abierto is stored even if it was published months ago.
    """
    all_tenders: List[SecopTenderDTO] = []
    seen_ids: set[str] = set()

    def _add_unique(batch: List[SecopTenderDTO], label: str) -> int:
        added = 0
        for tender in batch:
            if tender.external_id in seen_ids:
                continue
            if not is_dashboard_active_tender(
                state=tender.state,
                apertura_estado=tender.apertura_estado,
            ):
                continue
            seen_ids.add(tender.external_id)
            all_tenders.append(tender)
            added += 1
        logger.info(f"{label}: fetched {len(batch)}, added {added} unique active")
        return added

    cma_batch = fetch_recent_tenders(
        since_timestamp=None,
        contract_modality=MODALITY_CONCURSO_MERITOS_ABIERTO,
        estado=ESTADO_PUBLICADO,
        apertura_estado=ESTADO_APERTURA_ABIERTO,
    )
    cma_kept = [
        tender
        for tender in cma_batch
        if should_ingest_concurso_meritos(
            contract_type=tender.contract_type,
            object_text=tender.object_text,
            unspsc_code=tender.unspsc_code,
        )
    ]
    _add_unique(cma_kept, "Concurso méritos (tipo Interventoría/Consultoría infra)")

    obra_batch = fetch_recent_tenders(
        since_timestamp=None,
        contract_modality=MODALITY_LICITACION_OBRA_PUBLICA,
        estado=ESTADO_PUBLICADO,
        apertura_estado=ESTADO_APERTURA_ABIERTO,
    )
    _add_unique(obra_batch, "Licitación pública Obra Publica")

    logger.info(f"MVP SECOP fetch complete: {len(all_tenders)} unique active tenders")
    return all_tenders

