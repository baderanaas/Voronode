"""Uploads store what the document says: no NaN money, no merged contracts,
no made-up extraction confidence."""

import math
from datetime import date
from unittest.mock import patch

import pandas as pd

from backend.ingestion.pipeline import nodes
from backend.ingestion.budget_extractor import BudgetExtractor
from backend.ingestion.contract_extractor import ContractExtractor
from backend.ingestion.extractor import extraction_confidence
from backend.ingestion.pipeline.nodes import _dict_to_invoice


def _budget_lines(rows):
    with patch("backend.ingestion.budget_extractor.GroqClient"):
        extractor = BudgetExtractor()
    return extractor._parse_budget_lines(pd.DataFrame(rows), {})


def test_blank_budget_cells_are_not_stored_as_nan():
    lines = _budget_lines({
        "Cost Code": ["01-100", "02-200"],
        "Description": ["Site work", None],
        "Budget": [1000, 500],
        "Spent": [None, 200],
        "Remaining": [None, 300],
    })

    assert [line["cost_code"] for line in lines] == ["01-100", "02-200"]
    for line in lines:
        assert not any(math.isnan(line[k]) for k in ("allocated", "spent", "remaining"))
    assert lines[0]["spent"] == 0
    assert lines[0]["remaining"] == 1000
    assert lines[1]["description"] == ""


def test_budget_row_with_blank_allocation_is_skipped():
    lines = _budget_lines({"Cost Code": ["01-100"], "Budget": [None], "Spent": [10]})

    assert lines == []


def _contract(data):
    with patch("backend.ingestion.contract_extractor.GroqClient"):
        extractor = ContractExtractor()
    base = {
        "contractor_id": "Acme", "project_id": "P1", "value": 1000,
        "retention_rate": 0.1, "start_date": date(2026, 1, 1), "end_date": date(2026, 12, 31),
    }
    warnings = []
    return extractor._build_contract_model({**base, **data}, warnings), warnings


def test_contracts_without_an_id_do_not_share_one():
    first, warnings = _contract({"contract_id": ""})
    other, _ = _contract({"project_id": "P2"})

    assert first.id and other.id
    assert first.id != other.id
    assert any("No contract id" in w for w in warnings)


def test_reuploading_a_contract_without_an_id_keeps_its_id():
    first, _ = _contract({})
    again, _ = _contract({"contract_id": None})

    assert first.id == again.id


def test_contract_id_from_the_document_is_kept():
    contract, warnings = _contract({"contract_id": " CONTRACT-042 "})

    assert contract.id == "CONTRACT-042"
    assert warnings == []


def test_incomplete_invoice_is_not_stored_at_confidence_0_9():
    data = {
        "invoice_number": "INV-2026-0001",
        "date": "2026-03-01",
        "total_amount": 100,
        "line_items": [{"description": "Work", "quantity": 1, "unit_price": 100,
                        "total": 100, "cost_code": "99-999"}],
    }

    invoice = _dict_to_invoice(data)

    assert invoice.extraction_confidence == extraction_confidence(data)
    assert invoice.extraction_confidence < 0.9


def test_pipeline_and_upload_tool_score_confidence_the_same_way():
    assert nodes.extraction_confidence is extraction_confidence
