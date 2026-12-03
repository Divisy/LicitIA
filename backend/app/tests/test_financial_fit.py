from types import SimpleNamespace

from app.services.financial_fit import evaluate_financial_fit


def _capacity(**kwargs):
    defaults = dict(
        liquidity=1.62,
        indebtedness=0.57,
        interest_coverage=6.5,
        return_on_equity=0.05,
        return_on_assets=0.02,
        working_capital=1_700_000_000,
    )
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def _item(key, **value):
    return {"key": key, "value": value}


def _sections(*items):
    return [{"key": "indicadores_financieros", "items": list(items)}]


def test_rup_meets_a_minimum_liquidity():
    result = evaluate_financial_fit(
        _sections(_item("liquidez_corriente", operator=">=", threshold=1.5)),
        _capacity(),
    )
    assert result["status"] == "cumple"
    assert result["indicators"][0]["status"] == "cumple"
    assert "1,62" in result["indicators"][0]["detail"]


def test_rup_fails_when_debt_is_above_the_maximum():
    result = evaluate_financial_fit(
        _sections(_item("endeudamiento", operator="<=", threshold=0.5)),
        _capacity(indebtedness=0.57),
    )
    assert result["status"] == "no_cumple"
    assert result["indicators"][0]["status"] == "no_cumple"


def test_a_missing_rup_indicator_cannot_be_affirmed():
    result = evaluate_financial_fit(
        _sections(_item("cobertura_intereses", operator=">=", threshold=1)),
        _capacity(interest_coverage=None),
    )
    assert result["indicators"][0]["status"] == "no_se_puede_afirmar"
    assert result["status"] == "no_se_puede_afirmar"


def test_one_failure_makes_the_tender_fail():
    result = evaluate_financial_fit(
        _sections(
            _item("liquidez_corriente", operator=">=", threshold=1.5),
            _item("endeudamiento", operator="<=", threshold=0.4),
        ),
        _capacity(),
    )
    assert result["status"] == "no_cumple"


def test_a_value_that_passes_only_one_budget_range_is_not_affirmed():
    result = evaluate_financial_fit(
        _sections(
            _item(
                "liquidez_corriente",
                threshold_by_range={
                    "rango_1": {"operator": ">=", "threshold": 1.3},
                    "rango_2": {"operator": ">=", "threshold": 1.8},
                },
            )
        ),
        _capacity(liquidity=1.62),
    )
    assert result["indicators"][0]["status"] == "no_se_puede_afirmar"


def test_working_capital_uses_the_peso_minimum():
    result = evaluate_financial_fit(
        _sections(_item("capital_trabajo", min_amount_cop=2_000_000_000)),
        _capacity(working_capital=1_700_000_000),
    )
    assert result["indicators"][0]["status"] == "no_cumple"


def test_without_a_rup_the_check_says_so():
    result = evaluate_financial_fit(
        _sections(_item("liquidez_corriente", operator=">=", threshold=1)),
        None,
    )
    assert result["status"] == "sin_rup"
