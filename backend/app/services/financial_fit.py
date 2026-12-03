"""Compare a company's RUP indicators with the thresholds a tender requires."""
from __future__ import annotations

from typing import Any, Optional

_RUP_FIELDS = {
    "liquidez_corriente": "liquidity",
    "endeudamiento": "indebtedness",
    "cobertura_intereses": "interest_coverage",
    "rentabilidad_patrimonio": "return_on_equity",
    "rentabilidad_activo": "return_on_assets",
    "capital_trabajo": "working_capital",
}

_COMPARED_KEYS = set(_RUP_FIELDS) | {"patrimonio_minimo"}


def evaluate_financial_fit(
    sections: list[dict],
    capacity: Any,
    *,
    official_budget: Optional[float] = None,
) -> dict:
    """Return whether the RUP meets each numeric indicator in the pliego."""
    items = _indicator_items(sections)
    if capacity is None:
        return {
            "status": "sin_rup",
            "detail": "No hay un RUP cargado para esta cuenta.",
            "indicators": [],
        }
    if not items:
        return {
            "status": "no_se_puede_afirmar",
            "detail": "Esta licitación no tiene indicadores numéricos para comparar con el RUP.",
            "indicators": [],
        }

    indicators = [_compare_item(item, capacity, official_budget) for item in items]
    statuses = {row["status"] for row in indicators}
    if "no_cumple" in statuses:
        status = "no_cumple"
        detail = "El RUP no cumple uno o más indicadores de esta licitación."
    elif statuses == {"cumple"}:
        status = "cumple"
        detail = "El RUP cumple los indicadores comparables de esta licitación."
    else:
        status = "no_se_puede_afirmar"
        detail = "Faltan datos para afirmar que el RUP cumple todos los indicadores."
    return {"status": status, "detail": detail, "indicators": indicators}


def _indicator_items(sections: list[dict]) -> list[dict]:
    items: list[dict] = []
    for section in sections or []:
        if section.get("key") != "indicadores_financieros":
            continue
        for item in section.get("items") or []:
            if item.get("key") in _COMPARED_KEYS:
                items.append(item)
    return items


def _company_value(capacity: Any, key: str) -> Optional[float]:
    field = _RUP_FIELDS.get(key)
    if not field:
        return None
    raw = getattr(capacity, field, None)
    if raw is None and isinstance(capacity, dict):
        raw = capacity.get(field)
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _compare_item(item: dict, capacity: Any, official_budget: Optional[float]) -> dict:
    key = str(item.get("key") or "")
    value = item.get("value") if isinstance(item.get("value"), dict) else {}
    company = _company_value(capacity, key)
    base = {"key": key, "company_value": company}

    if key == "patrimonio_minimo":
        return {
            **base,
            "status": "no_se_puede_afirmar",
            "detail": "El RUP guardado no trae el patrimonio para comparar este mínimo.",
        }
    if company is None:
        return {
            **base,
            "status": "no_se_puede_afirmar",
            "detail": "El RUP no trae este indicador.",
        }

    ranges = value.get("threshold_by_range") if isinstance(value.get("threshold_by_range"), dict) else None
    if ranges and ranges.get("rango_1") and ranges.get("rango_2"):
        return {**base, **_compare_ranges(company, ranges)}

    minimum_cop = value.get("min_amount_cop")
    if key == "capital_trabajo" and isinstance(minimum_cop, (int, float)) and minimum_cop > 0:
        return {**base, **_verdict(company, ">=", float(minimum_cop), money=True)}

    operator = value.get("operator")
    threshold = value.get("threshold")
    if operator in {">=", "<="} and isinstance(threshold, (int, float)):
        return {**base, **_verdict(company, operator, float(threshold), money=key == "capital_trabajo")}

    if value.get("ctd_percentage") is not None and not official_budget:
        return {
            **base,
            "status": "no_se_puede_afirmar",
            "detail": "El capital de trabajo depende del presupuesto y el anticipo del contrato.",
        }
    return {
        **base,
        "status": "no_se_puede_afirmar",
        "detail": "El pliego no deja un umbral numérico para este indicador.",
    }


def _compare_ranges(company: float, ranges: dict) -> dict:
    outcomes = []
    for range_key in ("rango_1", "rango_2"):
        entry = ranges.get(range_key) or {}
        operator = entry.get("operator")
        threshold = entry.get("threshold")
        if operator not in {">=", "<="} or not isinstance(threshold, (int, float)):
            return {
                "status": "no_se_puede_afirmar",
                "detail": "El umbral depende del rango del presupuesto y no quedó numérico.",
            }
        outcomes.append(_passes(company, operator, float(threshold)))
    if all(outcomes):
        return {
            "status": "cumple",
            "detail": f"El RUP tiene {_fmt(company)} y cumple los dos rangos del pliego.",
        }
    if not any(outcomes):
        return {
            "status": "no_cumple",
            "detail": f"El RUP tiene {_fmt(company)} y no cumple ninguno de los dos rangos del pliego.",
        }
    return {
        "status": "no_se_puede_afirmar",
        "detail": f"El RUP tiene {_fmt(company)}. Cumplir depende del rango de presupuesto del contrato.",
    }


def _verdict(company: float, operator: str, threshold: float, *, money: bool) -> dict:
    passed = _passes(company, operator, threshold)
    shown_company = _fmt_money(company) if money else _fmt(company)
    shown_threshold = _fmt_money(threshold) if money else _fmt(threshold)
    symbol = "≥" if operator == ">=" else "≤"
    relation = "cumple" if passed else "no cumple"
    return {
        "status": "cumple" if passed else "no_cumple",
        "detail": f"El RUP tiene {shown_company} y el pliego pide {symbol} {shown_threshold}. {relation.capitalize()}.",
    }


def _passes(company: float, operator: str, threshold: float) -> bool:
    if operator == ">=":
        return company + 1e-9 >= threshold
    return company <= threshold + 1e-9


def _fmt(value: float) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")


def _fmt_money(value: float) -> str:
    whole = f"{int(round(value)):,}".replace(",", ".")
    return f"${whole}"
