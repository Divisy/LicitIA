from types import SimpleNamespace

from app.services.acta_assignment import (
    ActaIdentity,
    extract_acta_parties_and_value,
    extract_contract_number_from_filename,
    extract_contract_number_from_text,
    match_contract_rows,
    match_rows_by_document_name,
    match_rows_by_entity_and_value,
    same_contract,
)


def _row(number: str):
    return SimpleNamespace(contract_number=number)


def test_certificate_sentence_matches_the_rup_number():
    text = (
        "Contrato de Obra Pública No. 031 de 1.990, en la adecuación y "
        "construcción de canchas, valor de $ 9.970.530."
    )
    found = extract_contract_number_from_text(text)
    assert found is not None
    assert same_contract("031 de 1990", found)
    result = match_contract_rows(
        [_row("031 de 1990"), _row("537 de 1990")],
        found,
    )
    assert result.status == "assigned"
    assert result.rows[0].contract_number == "031 de 1990"


def test_a_different_contract_from_the_same_year_does_not_match():
    assert same_contract("537 de 1990", "031 de 1990") is False


def test_filename_number_matches_the_rup_row():
    found = extract_contract_number_from_filename(
        "11. IDRD Contrato 031 de 1990.pdf"
    )
    assert same_contract("031 de 1990", found or "")
    result = match_contract_rows([_row("1232 DE 2006")], "1232 de 2006")
    assert result.status == "assigned"


def test_short_number_does_not_swallow_a_longer_code():
    assert same_contract("042/87-DMALS", "042") is False
    assert same_contract("042/87-DMALS", "042/87-DMALS") is True


def test_same_number_in_two_partner_rows_is_one_assignment():
    result = match_contract_rows(
        [_row("1232 DE 2006"), _row("1232 DE 2006")],
        "Contrato No. 1232 de 2006",
    )
    assert result.status == "assigned"
    assert len(result.rows) == 2


def test_same_number_in_two_years_is_ambiguous_without_a_year():
    result = match_contract_rows(
        [_row("1232 DE 2006"), _row("1232 DE 2010")],
        "1232",
    )
    assert result.status == "ambiguous"


def _rup_row(number, entity, smmlv, contractor="Otto Harry Garcia Zamudio", pesos=None):
    return SimpleNamespace(
        contract_number=number,
        contracting_entity=entity,
        contractor_name=contractor,
        amount_smmlv=smmlv,
        amount=pesos,
    )


def test_acta_text_reads_entity_contractor_and_smmlv():
    text = (
        "Entidad contratante: Secretaría de Integración Social. "
        "Contratista: Otto Harry García Zamudio. "
        "Valor del contrato ejecutado: 1.219,32 SMMLV."
    )
    entity, contractor, smmlv, pesos = extract_acta_parties_and_value(text)
    assert entity.startswith("Secretaría de Integración Social")
    assert "Otto Harry" in contractor
    assert smmlv == 1219.32
    assert pesos is None


def test_entity_and_smmlv_select_the_rup_row():
    rows = [
        _rup_row("RUP-1", "SECRETARIA DE INTEGRACION SOCIAL", 1219.32),
        _rup_row("RUP-2", "INVIAS", 222.95),
    ]
    result = match_rows_by_entity_and_value(
        rows,
        ActaIdentity(
            entity="Secretaría Distrital de Integración Social",
            amount_smmlv=1219.32,
        ),
    )
    assert result.status == "assigned"
    assert result.rows[0].contract_number == "RUP-1"


def test_repeated_value_uses_the_contractor():
    rows = [
        _rup_row("RUP-27", "INSTITUTO DE DESARROLLO URBANO", 490.54, contractor="Consorcio Vial Norte"),
        _rup_row("RUP-117", "INSTITUTO DE DESARROLLO URBANO", 490.54, contractor="Otto Harry Garcia Zamudio"),
    ]
    result = match_rows_by_entity_and_value(
        rows,
        ActaIdentity(
            entity="Instituto de Desarrollo Urbano",
            contractor="Otto Harry García Zamudio",
            amount_smmlv=490.54,
        ),
    )
    assert result.status == "assigned"
    assert result.rows[0].contract_number == "RUP-117"


def test_filename_consortium_selects_the_only_matching_row():
    rows = [
        _rup_row(
            "RUP-126",
            "INSTITUTO DE DESARROLLO URBANO",
            31548.26,
            contractor="GV GARCIA VILLA INGENIEROS SAS - CONSORCIO SANTA MARIA 2014",
        ),
        _rup_row(
            "RUP-127",
            "FONDO DE DESARROLLO LOCAL DE USAQUEN",
            3731.53,
            contractor="GV GARCIA VILLA INGENIEROS SAS - CONSORCIO SAN JUAN",
        ),
    ]
    result = match_rows_by_document_name(
        rows,
        "CERT.SANTA MARIA DIC.03.pdf",
        ActaIdentity(),
    )
    assert result.status == "assigned"
    assert result.rows[0].contract_number == "RUP-126"


def test_a_consortium_shared_by_two_rows_is_not_assigned():
    rows = [
        _rup_row("RUP-118", "SECRETARIA DE EDUCACION", 836.55, contractor="CONSORCIO VIVIENDA ESCOLAR 2009"),
        _rup_row("RUP-122", "SECRETARIA DE EDUCACION", 836.55, contractor="CONSORCIO VIVIENDA ESCOLAR 2009"),
    ]
    result = match_rows_by_document_name(
        rows,
        "CER.CONSORCIO VIVIENDA ESCOLAR (2).pdf",
        ActaIdentity(),
    )
    assert result.status == "ambiguous"
    assert "RUP-118" in result.detail
    assert "RUP-122" in result.detail


def test_repeated_value_without_a_single_contractor_stays_unassigned():
    rows = [
        _rup_row("RUP-27", "IDU", 490.54, contractor="Consorcio Vial Norte"),
        _rup_row("RUP-117", "IDU", 490.54, contractor="Otto Harry Garcia Zamudio"),
    ]
    result = match_rows_by_entity_and_value(
        rows,
        ActaIdentity(entity="IDU", amount_smmlv=490.54),
    )
    assert result.status == "ambiguous"


def test_year_picks_one_contract_when_the_number_repeats():
    result = match_contract_rows(
        [_row("1232 DE 2006"), _row("1232 DE 2010")],
        "1232 de 2006",
    )
    assert result.status == "assigned"
    assert result.rows[0].contract_number == "1232 DE 2006"
