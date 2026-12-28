import inspect
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from core.integrations.nilvera.config import NilveraEndpoints
from core.integrations.nilvera.errors import (
    NilveraApiError,
    NilveraAuthError,
    NilveraNotFoundError,
    NilveraServerError,
    NilveraTimeoutError,
    NilveraValidationError,
)
from core.integrations.nilvera.status_mapper import ProviderInvoiceOutcome
from scripts.nilvera_sandbox_selector import (
    CREATE_RETURN_DISCOVERY_TARGET,
    CREATE_RETURN_RECONCILIATION_TARGET,
    INCOMING_ANSWER_DISCOVERY_TARGET,
    INCOMING_FIXTURE_TARGET,
    PREFLIGHT_TARGET,
    RECONCILIATION_TARGET,
    SANDBOX_FILE,
    select_test_target,
)
from tests.nilvera_sandbox_fixture import (
    AMBIGUOUS_WRITE,
    ANSWER_STATE_APPROVED,
    ANSWER_STATE_AUTOMATIC,
    ANSWER_STATE_NOT_RECORDED,
    ANSWER_STATE_REJECTED,
    ANSWER_STATE_UNKNOWN,
    ANSWER_STATE_UNSUPPORTED,
    ANSWER_STATE_WAITING,
    DEFINITIVE_REJECTION,
    DIRECT_LOOKUP_FOUND,
    DIRECT_LOOKUP_NOT_FOUND,
    ENVELOPE_STATUS_COMPLETED,
    ENVELOPE_STATUS_FAILED,
    ENVELOPE_STATUS_NOT_AVAILABLE,
    ENVELOPE_STATUS_PENDING,
    ENVELOPE_STATUS_TARGET_RECEIVED,
    ENVELOPE_STATUS_UNKNOWN,
    FIELD_MISSING,
    FIELD_PRESENT,
    FORMAT_VALID,
    FOUND,
    HISTORY_ACTOR_MIXED,
    HISTORY_ACTOR_NOT_RECORDED,
    HISTORY_ACTOR_SYSTEM,
    HISTORY_ACTOR_USER,
    HISTORY_ANSWER_CONFLICT,
    HISTORY_ANSWER_NOT_FOUND,
    HISTORY_COUNT_MULTIPLE,
    HISTORY_COUNT_ONE,
    HISTORY_COUNT_ZERO,
    MATCH_COUNT_ONE,
    MATCH_COUNT_ZERO,
    NOT_FOUND_OR_NOT_VISIBLE,
    PAGE_COUNT_ONE,
    PAGE_COUNT_TWO_TO_FIVE,
    RECONCILIATION_MAX_PAGES,
    SANDBOX_FIXTURE_SERIES,
    TOTAL_MISMATCH,
    ReadOnlySandboxClient,
    SandboxFixtureBlocked,
    SandboxFixtureFailed,
    build_fixture_identity,
    build_fixture_payload,
    build_fixture_request_uuid,
    classify_fixture_payload_contract,
    classify_incoming_answer_state,
    classify_purchase_histories,
    company_owns_alias,
    ensure_fixture_invoice_date,
    ensure_fixture_payload_contract,
    evaluate_incoming_answer_candidate,
    fixture_correlation_label,
    incoming_answer_candidate_tag,
    incoming_answer_discovery_window,
    parse_envelope_status,
    parse_pilot_invoice_date,
    pilot_invoice_datetime,
    prepare_incoming_commercial_fixture,
    reconcile_incoming_commercial_fixture,
    select_company_owned_alias,
)

SENDER_KEY = "sender-sandbox-key-value"
RECEIVER_KEY = "receiver-sandbox-key-value"
HMAC_KEY = "fixture-correlation-key-is-at-least-32-bytes"
SELLER_TAX_NUMBER = "1111111111"
BUYER_TAX_NUMBER = "2222222222"
RUN_ID = "31000000000"
NOW = datetime(2026, 8, 6, 12, 0, tzinfo=UTC)
PILOT_DATE = "2026-08-06"
FIXTURE_IDENTITY = build_fixture_identity(year=NOW.year, run_id=RUN_ID, hmac_key=HMAC_KEY)
PROVIDER_UUID = str(build_fixture_request_uuid(FIXTURE_IDENTITY, HMAC_KEY))
INVOICE_NUMBER = "SYR2026000000001"


def test_workflow_sandbox_modes_are_mutually_exclusive():
    workflow = (Path(__file__).parents[3] / ".github/workflows/nilvera-sandbox-e2e.yml").read_text()
    sandbox_test = (Path(__file__).parents[1] / "integration/test_nilvera_sandbox_e2e.py").read_text()

    assert "run_preflight:" in workflow
    assert "run_outgoing_contract:" in workflow
    assert "run_incoming_fixture:" in workflow
    assert "run_incoming_answer_discovery:" in workflow
    assert "run_reconciliation:" in workflow
    assert "run_create_return_discovery:" in workflow
    assert "run_create_return_reconciliation:" in workflow
    assert "reconciliation_source_timestamp:" in workflow
    assert "pilot_invoice_date:" in workflow
    assert 'description: "Explicit invoice IssueDate for the approved Sandbox mutation (YYYY-MM-DD)"' in workflow
    assert "default: false" in workflow
    assert "scripts/nilvera_sandbox_selector.py" in workflow
    assert workflow.count("NILVERA_PILOT_INVOICE_DATE: ${{ inputs.pilot_invoice_date }}") == 1
    assert "PILOT_INVOICE_DATE: ${{ inputs.pilot_invoice_date }}" in workflow
    assert "secrets.NILVERA_PILOT_INVOICE_DATE" not in workflow
    assert "BLOCKED_INVALID_OR_MISSING_PILOT_INVOICE_DATE" in workflow
    assert 'if [ "${RUN_PREFLIGHT}" = "true" ]; then' in workflow
    assert 'elif [ "${RUN_INCOMING_FIXTURE}" = "true" ]; then' in workflow
    assert "BLOCKED_MISSING_PREFLIGHT_SANDBOX_CONFIGURATION" in workflow
    assert "BLOCKED_EXACT_HEAD_NOT_APPROVED" in workflow
    assert "BLOCKED_PROVIDER_WRITE_NOT_CONFIRMED" in workflow
    assert "BLOCKED_TEST_ACCOUNT_NOT_ATTESTED" in workflow
    assert "BLOCKED_MISSING_ANSWER_SANDBOX_CONFIGURATION" in workflow
    assert "BLOCKED_MISSING_ANSWER_DISCOVERY_SANDBOX_CONFIGURATION" in workflow
    assert "RECONCILIATION_SOURCE_RUN_ID" in workflow
    assert "RECONCILIATION_SOURCE_TIMESTAMP" in workflow
    assert "summary.provider_uuid != target_provider_uuid" in sandbox_test
    assert 'summary.invoice_number.startswith(f"TST' not in sandbox_test
    assert "WORKFLOW_RUN_ATTEMPT: ${{ github.run_attempt }}" in workflow
    assert "NILVERA_INCOMING_ANSWER_ENABLED: ${{ inputs.run_incoming_answer }}" in workflow
    assert "NILVERA_CREATE_RETURN_ENABLED: ${{ inputs.run_create_return_discovery }}" in workflow
    assert "BLOCKED_MISSING_CREATE_RETURN_SANDBOX_CONFIGURATION" in workflow
    with pytest.raises(ValueError, match="BLOCKED_MUTUALLY_EXCLUSIVE_SANDBOX_MODES"):
        select_test_target(run_incoming_fixture=True, run_incoming_answer=True, run_reconciliation=False)
    with pytest.raises(ValueError, match="BLOCKED_MUTUALLY_EXCLUSIVE_SANDBOX_MODES"):
        select_test_target(run_incoming_fixture=False, run_incoming_answer=True, run_reconciliation=True)
    with pytest.raises(ValueError, match="BLOCKED_MUTUALLY_EXCLUSIVE_SANDBOX_MODES"):
        select_test_target(
            run_incoming_fixture=False,
            run_incoming_answer=True,
            run_incoming_answer_discovery=True,
        )
    with pytest.raises(ValueError, match="BLOCKED_MUTUALLY_EXCLUSIVE_SANDBOX_MODES"):
        select_test_target(
            run_incoming_fixture=False,
            run_incoming_answer=True,
            run_create_return_discovery=True,
        )
    with pytest.raises(ValueError, match="BLOCKED_MUTUALLY_EXCLUSIVE_SANDBOX_MODES"):
        select_test_target(
            run_incoming_fixture=False,
            run_incoming_answer=False,
            run_create_return_discovery=True,
            run_create_return_reconciliation=True,
        )
    with pytest.raises(ValueError, match="BLOCKED_MUTUALLY_EXCLUSIVE_SANDBOX_MODES"):
        select_test_target(
            run_preflight=True,
            run_outgoing_contract=True,
            run_incoming_fixture=False,
            run_incoming_answer=False,
        )
    with pytest.raises(ValueError, match="BLOCKED_SANDBOX_MODE_REQUIRED"):
        select_test_target(
            run_incoming_fixture=False,
            run_incoming_answer=False,
            run_reconciliation=False,
        )
    assert (
        select_test_target(
            run_preflight=True,
            run_incoming_fixture=False,
            run_incoming_answer=False,
        )
        == PREFLIGHT_TARGET
    )
    assert (
        select_test_target(
            run_outgoing_contract=True,
            run_incoming_fixture=False,
            run_incoming_answer=False,
        )
        == SANDBOX_FILE
    )
    assert select_test_target(run_incoming_fixture=True, run_incoming_answer=False) == INCOMING_FIXTURE_TARGET
    assert select_test_target(run_incoming_fixture=False, run_incoming_answer=False, run_reconciliation=True) == RECONCILIATION_TARGET
    assert (
        select_test_target(
            run_incoming_fixture=False,
            run_incoming_answer=False,
            run_incoming_answer_discovery=True,
        )
        == INCOMING_ANSWER_DISCOVERY_TARGET
    )
    assert (
        select_test_target(
            run_incoming_fixture=False,
            run_incoming_answer=False,
            run_create_return_discovery=True,
        )
        == CREATE_RETURN_DISCOVERY_TARGET
    )
    assert (
        select_test_target(
            run_incoming_fixture=False,
            run_incoming_answer=False,
            run_create_return_reconciliation=True,
        )
        == CREATE_RETURN_RECONCILIATION_TARGET
    )


def test_incoming_answer_discovery_is_get_only_and_does_not_enable_mutation_gate():
    workflow = (Path(__file__).parents[3] / ".github/workflows/nilvera-sandbox-e2e.yml").read_text()
    sandbox_test = (Path(__file__).parents[1] / "integration/test_nilvera_sandbox_e2e.py").read_text()

    mutation_gate = workflow[
        workflow.index("mutation_requested=false") : workflow.index('if [ "${RUN_PREFLIGHT}" = "true" ]; then')
    ]
    test_step = workflow.split("      - name: Run Nilvera Sandbox E2E Tests\n", 1)[1].split("\n      - name:", 1)[0]

    assert "RUN_INCOMING_ANSWER_DISCOVERY" not in mutation_gate
    assert "NILVERA_INCOMING_ANSWER_ENABLED: ${{ inputs.run_incoming_answer }}" in test_step
    assert "NILVERA_E2E_INCOMING_ANSWER_DISCOVERY_ALLOWED: ${{ inputs.run_incoming_answer_discovery }}" in test_step
    assert "ReadOnlySandboxClient(client)" in sandbox_test
    assert 'record_property("provider_write_count", "0")' in sandbox_test
    assert "BLOCKED_NO_ELIGIBLE_TEST_INVOICE" in sandbox_test
    assert "eligible_candidate_count_class" in sandbox_test
    assert "summary.invoice_number.startswith(SANDBOX_FIXTURE_SERIES)" in sandbox_test
    assert "hmac.compare_digest(" in sandbox_test


def test_incoming_answer_candidate_tag_is_deterministic_and_hides_provider_uuid():
    first = incoming_answer_candidate_tag(PROVIDER_UUID, HMAC_KEY)
    second = incoming_answer_candidate_tag(PROVIDER_UUID, HMAC_KEY)

    assert first == second
    assert first.startswith("ANS-")
    assert len(first) == 20
    assert PROVIDER_UUID not in first


@pytest.mark.parametrize(
    ("provider_uuid", "hmac_key"),
    [("not-a-uuid", HMAC_KEY), (PROVIDER_UUID, "short")],
)
def test_incoming_answer_candidate_tag_fails_closed_for_invalid_input(provider_uuid, hmac_key):
    with pytest.raises(SandboxFixtureBlocked, match="BLOCKED_INVALID_ANSWER_CANDIDATE_TAG_INPUT"):
        incoming_answer_candidate_tag(provider_uuid, hmac_key)


def test_create_return_workflow_is_exact_head_single_attempt_and_sandbox_only():
    workflow = (Path(__file__).parents[3] / ".github/workflows/nilvera-sandbox-e2e.yml").read_text()
    sandbox_test = (Path(__file__).parents[1] / "integration/test_nilvera_sandbox_e2e.py").read_text()

    assert "environment: nilvera-sandbox" in workflow
    assert "NILVERA_CREATE_RETURN_ENABLED: ${{ inputs.run_create_return_discovery }}" in workflow
    assert "NILVERA_E2E_CREATE_RETURN_ALLOWED: ${{ inputs.run_create_return_discovery }}" in workflow
    assert "WORKFLOW_RUN_ATTEMPT: ${{ github.run_attempt }}" in workflow
    assert "BLOCKED_EXACT_HEAD_NOT_APPROVED" in workflow
    assert "BLOCKED_PROVIDER_WRITE_NOT_CONFIRMED" in workflow
    assert "BLOCKED_TEST_ACCOUNT_NOT_ATTESTED" in workflow
    assert "provider_write_count != 1" in sandbox_test
    assert 'patch.object(receiver, "post", wraps=receiver.post)' in sandbox_test
    assert "retryable=False" in sandbox_test
    assert "api.nilvera.com" not in workflow


def test_workflow_explicit_date_gate_is_fail_closed_and_mode_scoped():
    workflow = (Path(__file__).parents[3] / ".github/workflows/nilvera-sandbox-e2e.yml").read_text()
    preflight_start = workflow.index('if [ "${RUN_PREFLIGHT}" = "true" ]; then')
    fixture_start = workflow.index('elif [ "${RUN_INCOMING_FIXTURE}" = "true" ]; then')
    reconciliation_start = workflow.index('elif [ "${RUN_RECONCILIATION}" = "true" ]; then')
    answer_start = workflow.index('elif [ "${RUN_INCOMING_ANSWER}" = "true" ]; then')
    outgoing_start = workflow.index('elif [ "${RUN_OUTGOING_CONTRACT}" = "true" ]')
    test_step_start = workflow.index("- name: Run Nilvera Sandbox E2E Tests")

    preflight_gate = workflow[preflight_start:fixture_start]
    fixture_gate = workflow[fixture_start:reconciliation_start]
    reconciliation_gate = workflow[reconciliation_start:answer_start]
    answer_gate = workflow[answer_start:outgoing_start]
    mutation_gate = workflow[workflow.index("mutation_requested=false") : preflight_start]

    assert "PILOT_INVOICE_DATE" not in preflight_gate
    assert "PILOT_INVOICE_DATE" not in reconciliation_gate
    assert "date.fromisoformat(value)" in fixture_gate
    assert "parsed.isoformat() != value" in fixture_gate
    assert "BLOCKED_INVALID_OR_MISSING_PILOT_INVOICE_DATE" in fixture_gate
    assert "date.fromisoformat(value)" in answer_gate
    assert "parsed.isoformat() != value" in answer_gate
    assert "BLOCKED_INVALID_OR_MISSING_PILOT_INVOICE_DATE" in answer_gate
    assert "datetime.now" not in workflow
    assert "date.today" not in workflow
    assert "BLOCKED_EXACT_HEAD_NOT_APPROVED" in mutation_gate
    assert "BLOCKED_DUPLICATE_FIXTURE_RUN_ATTEMPT" in mutation_gate
    assert fixture_start < test_step_start
    assert answer_start < test_step_start


def test_reconciliation_identity_remains_source_run_based_without_date_input():
    sandbox_test = (Path(__file__).parents[1] / "integration/test_nilvera_sandbox_e2e.py").read_text()
    reconciliation_start = sandbox_test.index("async def test_sandbox_reconcile_incoming_commercial_invoice_fixture")
    create_return_start = sandbox_test.index("async def test_sandbox_create_return_contract_discovery")
    reconciliation_test = sandbox_test[reconciliation_start:create_return_start]

    assert 'source_run_id = os.environ.get("NILVERA_E2E_SOURCE_RUN_ID", "")' in reconciliation_test
    assert 'source_timestamp = os.environ.get("NILVERA_E2E_SOURCE_RUN_TIMESTAMP", "")' in reconciliation_test
    assert "NILVERA_PILOT_INVOICE_DATE" not in reconciliation_test
    assert "reconcile_incoming_commercial_fixture(" in reconciliation_test
    assert "run_id=source_run_id" in reconciliation_test
    assert "reference_time=reference_time" in reconciliation_test


async def test_read_only_client_blocks_non_get_methods_before_provider_access():
    delegate = SimpleNamespace(
        get=AsyncMock(return_value={"ok": True}),
        post=AsyncMock(),
        put=AsyncMock(),
        patch=AsyncMock(),
        delete=AsyncMock(),
        last_http_status=200,
    )
    client = ReadOnlySandboxClient(delegate)

    assert await client.get("/read") == {"ok": True}
    for method in (client.post, client.put, client.patch, client.delete):
        with pytest.raises(SandboxFixtureBlocked, match="BLOCKED_RECONCILIATION_NON_GET_METHOD"):
            await method("/blocked")

    delegate.get.assert_awaited_once_with("/read", retryable=False)
    delegate.post.assert_not_awaited()
    delegate.put.assert_not_awaited()
    delegate.patch.assert_not_awaited()
    delegate.delete.assert_not_awaited()
    assert client.exact_http_status == 200


def test_supported_series_and_deterministic_uuid_are_transferred_without_local_number_correlation():
    identity = build_fixture_identity(year=NOW.year, run_id=RUN_ID, hmac_key=HMAC_KEY)

    payload = build_fixture_payload(
        fixture_identity=identity,
        hmac_key=HMAC_KEY,
        seller_tax_number=SELLER_TAX_NUMBER,
        buyer_tax_number=BUYER_TAX_NUMBER,
        buyer_alias="urn:mail:defaultpk@sandbox.invalid",
        issue_date=NOW,
    )

    assert len(identity) == 16
    assert identity.startswith("TST2026")
    assert payload.EInvoice.InvoiceInfo.InvoiceSerieOrNumber == SANDBOX_FIXTURE_SERIES
    assert payload.EInvoice.InvoiceInfo.InvoiceSerieOrNumber != identity
    assert payload.EInvoice.InvoiceInfo.InvoiceSerieOrNumber != "LOCAL_VALUE_MUST_NOT_BE_USED"
    assert payload.EInvoice.InvoiceInfo.UUID == str(build_fixture_request_uuid(identity, HMAC_KEY))
    assert payload.EInvoice.InvoiceInfo.LineExtensionAmount == Decimal("1.00")
    assert payload.EInvoice.InvoiceInfo.GeneralKDV20Total == Decimal("0.20")
    assert payload.EInvoice.InvoiceInfo.GeneralAllowanceTotal == Decimal("0.00")
    assert payload.EInvoice.InvoiceInfo.PayableAmount == Decimal("1.20")
    assert payload.EInvoice.InvoiceInfo.KdvTotal == Decimal("0.20")
    assert fixture_correlation_label(identity, HMAC_KEY) != identity
    assert len(fixture_correlation_label(identity, HMAC_KEY)) == 12


@pytest.mark.parametrize("value", [None, "", "2026-8-06", "2026-02-30", "2026-08-06T00:00:00Z", " 2026-08-06"])
def test_pilot_invoice_date_missing_or_invalid_is_blocked(value):
    expected_code = "BLOCKED_MISSING_PILOT_INVOICE_DATE" if value in (None, "") else "BLOCKED_INVALID_PILOT_INVOICE_DATE"
    with pytest.raises(SandboxFixtureBlocked, match=expected_code):
        parse_pilot_invoice_date(value)


def test_pilot_invoice_date_is_exact_utc_midnight_without_timezone_shift():
    parsed = pilot_invoice_datetime(PILOT_DATE)

    assert parsed == datetime(2026, 8, 6, 0, 0, tzinfo=UTC)
    assert parsed.date().isoformat() == PILOT_DATE
    assert "datetime.now" not in inspect.getsource(prepare_incoming_commercial_fixture)


def test_incoming_answer_discovery_window_respects_31_day_contract():
    fixture_time = pilot_invoice_datetime(PILOT_DATE)

    start_date, end_date = incoming_answer_discovery_window(fixture_time)

    assert end_date == fixture_time + timedelta(days=1)
    assert end_date - start_date == timedelta(days=31)
    assert start_date <= fixture_time <= end_date


def test_incoming_answer_discovery_window_rejects_naive_fixture_time():
    with pytest.raises(SandboxFixtureBlocked, match="BLOCKED_INVALID_ANSWER_FIXTURE_SOURCE"):
        incoming_answer_discovery_window(datetime(2026, 8, 6))


def test_incoming_answer_eligibility_uses_authoritative_detail_and_status():
    summary = SimpleNamespace(
        provider_uuid=PROVIDER_UUID,
        answer_code="approved",
        status_code="error",
    )
    detail = SimpleNamespace(
        provider_uuid=PROVIDER_UUID,
        invoice_profile="TICARIFATURA",
        invoice_type="SATIS",
        answer_code=None,
    )
    status = SimpleNamespace(answer_code="waitingForApproval", status_code="SUCCEED")

    result = evaluate_incoming_answer_candidate(
        summary,
        detail,
        status,
        target_provider_uuid=PROVIDER_UUID,
    )

    assert result.eligible is True
    assert result.answer_waiting is True
    assert result.provider_ready is True


@pytest.mark.parametrize(
    ("answer_code", "status_code"),
    [
        ("unknown", "SUCCEED"),
        ("approved", "SUCCEED"),
        ("waitingForApproval", "waiting"),
    ],
)
def test_incoming_answer_eligibility_fails_closed_for_non_waiting_or_non_ready_status(answer_code, status_code):
    result = evaluate_incoming_answer_candidate(
        SimpleNamespace(provider_uuid=PROVIDER_UUID),
        SimpleNamespace(
            provider_uuid=PROVIDER_UUID,
            invoice_profile="TICARIFATURA",
            invoice_type="SATIS",
            answer_code=None,
        ),
        SimpleNamespace(answer_code=answer_code, status_code=status_code),
        target_provider_uuid=PROVIDER_UUID,
    )

    assert result.eligible is False


@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [
        (None, ANSWER_STATE_NOT_RECORDED),
        ("unknown", ANSWER_STATE_UNKNOWN),
        ("waitingForApproval", ANSWER_STATE_WAITING),
        ("approved", ANSWER_STATE_APPROVED),
        ("rejected", ANSWER_STATE_REJECTED),
        ("documentAnsweredAutomatically", ANSWER_STATE_AUTOMATIC),
        ("newProviderValue", ANSWER_STATE_UNSUPPORTED),
    ],
)
def test_incoming_answer_state_is_reduced_to_safe_metadata(raw_value, expected):
    assert classify_incoming_answer_state(raw_value) == expected


def test_purchase_history_classification_never_returns_raw_actor_or_description():
    result = classify_purchase_histories(
        [
            {
                "CreatedDate": "2026-08-10T12:00:00Z",
                "UserName": "private-operator-value",
                "Description": "Fatura onaylandı private-document-value",
            }
        ]
    )

    assert result.event_count_class == HISTORY_COUNT_ONE
    assert result.answer_event_class == ANSWER_STATE_APPROVED
    assert result.actor_class == HISTORY_ACTOR_USER
    assert "private" not in repr(result)


@pytest.mark.parametrize(
    ("payload", "count_class", "answer_class", "actor_class"),
    [
        ([], HISTORY_COUNT_ZERO, HISTORY_ANSWER_NOT_FOUND, HISTORY_ACTOR_NOT_RECORDED),
        (
            [{"Description": "Approved", "UserName": "system"}, {"Description": "Rejected", "UserName": "operator"}],
            HISTORY_COUNT_MULTIPLE,
            HISTORY_ANSWER_CONFLICT,
            HISTORY_ACTOR_MIXED,
        ),
        (
            [{"Description": "Otomatik olarak kabul edildi", "UserName": "Nilvera service"}],
            HISTORY_COUNT_ONE,
            ANSWER_STATE_AUTOMATIC,
            HISTORY_ACTOR_SYSTEM,
        ),
    ],
)
def test_purchase_history_classification_is_fail_closed_and_safe(payload, count_class, answer_class, actor_class):
    result = classify_purchase_histories(payload)

    assert result.event_count_class == count_class
    assert result.answer_event_class == answer_class
    assert result.actor_class == actor_class


def test_purchase_history_classification_rejects_non_list_payload():
    with pytest.raises(SandboxFixtureBlocked, match="BLOCKED_PURCHASE_HISTORY_PARSE"):
        classify_purchase_histories({"Content": []})


def test_fixture_date_preflight_rejects_timezone_shifted_dto():
    identity = build_fixture_identity(year=2026, run_id=RUN_ID, hmac_key=HMAC_KEY)
    shifted = datetime(2026, 8, 6, 0, 0, tzinfo=timezone(timedelta(hours=3)))
    payload = build_fixture_payload(
        fixture_identity=identity,
        hmac_key=HMAC_KEY,
        seller_tax_number=SELLER_TAX_NUMBER,
        buyer_tax_number=BUYER_TAX_NUMBER,
        buyer_alias="urn:mail:defaultpk@sandbox.invalid",
        issue_date=shifted,
    )

    with pytest.raises(SandboxFixtureBlocked, match="BLOCKED_FIXTURE_DATE_MISMATCH"):
        ensure_fixture_invoice_date(payload, parse_pilot_invoice_date(PILOT_DATE))


def test_fixture_payload_matches_official_send_model_contract_shape():
    identity = build_fixture_identity(year=NOW.year, run_id=RUN_ID, hmac_key=HMAC_KEY)
    payload = build_fixture_payload(
        fixture_identity=identity,
        hmac_key=HMAC_KEY,
        seller_tax_number=SELLER_TAX_NUMBER,
        buyer_tax_number=BUYER_TAX_NUMBER,
        buyer_alias="urn:mail:defaultpk@sandbox.invalid",
        issue_date=NOW,
    )
    serialized = payload.model_dump(mode="json", by_alias=True)
    classes = classify_fixture_payload_contract(payload)

    assert set(serialized) == {"EInvoice", "CustomerAlias"}
    assert set(serialized["EInvoice"]) == {"InvoiceInfo", "CompanyInfo", "CustomerInfo", "InvoiceLines"}
    assert set(serialized["EInvoice"]["InvoiceInfo"]) == {
        "UUID",
        "IssueDate",
        "InvoiceType",
        "InvoiceProfile",
        "InvoiceSerieOrNumber",
        "CurrencyCode",
        "ExchangeRate",
        "TaxExemptionReasonInfo",
        "LineExtensionAmount",
        "GeneralKDV1Total",
        "GeneralKDV8Total",
        "GeneralKDV10Total",
        "GeneralKDV18Total",
        "GeneralKDV20Total",
        "GeneralAllowanceTotal",
        "PayableAmount",
        "KdvTotal",
    }
    assert classes["InvoiceInfo"] == FIELD_PRESENT
    assert classes["Scenario"] == FIELD_MISSING
    assert classes["TaxTotal"] == FIELD_MISSING
    assert classes["WithholdingTaxTotal"] == FIELD_MISSING
    assert classes["LegalMonetaryTotal"] == FIELD_MISSING
    assert classes["SenderAlias"] == FIELD_MISSING
    assert classes["ReceiverAlias"] == FIELD_PRESENT
    assert all(
        classes[field] == FORMAT_VALID
        for field in (
            "InvoiceType",
            "InvoiceProfile",
            "CurrencyCode",
            "IssueDate",
            "InvoiceSerieOrNumber",
        )
    )


def test_fixture_payload_monetary_totals_are_consistent():
    identity = build_fixture_identity(year=NOW.year, run_id=RUN_ID, hmac_key=HMAC_KEY)
    payload = build_fixture_payload(
        fixture_identity=identity,
        hmac_key=HMAC_KEY,
        seller_tax_number=SELLER_TAX_NUMBER,
        buyer_tax_number=BUYER_TAX_NUMBER,
        buyer_alias="urn:mail:defaultpk@sandbox.invalid",
        issue_date=NOW,
    )
    classes = classify_fixture_payload_contract(payload)

    assert all(
        classes[field] == FORMAT_VALID
        for field in (
            "LineExtensionAmount",
            "InvoiceLines.KDVPercent",
            "InvoiceLines.KDVTotal",
            "GeneralKDV1Total",
            "GeneralKDV8Total",
            "GeneralKDV10Total",
            "GeneralKDV18Total",
            "GeneralKDV20Total",
            "GeneralAllowanceTotal",
            "KdvTotal",
            "PayableAmount",
        )
    )

    payload.EInvoice.InvoiceInfo.PayableAmount = Decimal("1.21")
    assert classify_fixture_payload_contract(payload)["PayableAmount"] == TOTAL_MISMATCH
    with pytest.raises(SandboxFixtureFailed, match="FIXTURE_PAYLOAD_CONTRACT_FAILED"):
        ensure_fixture_payload_contract(payload)


async def test_identical_sender_and_receiver_keys_block_before_provider_access():
    sender_client = SimpleNamespace(get=AsyncMock(), post=AsyncMock())
    receiver_client = SimpleNamespace(get=AsyncMock())

    with pytest.raises(SandboxFixtureBlocked, match="BLOCKED_IDENTICAL_SANDBOX_KEYS"):
        await prepare_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=SENDER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            buyer_alias="urn:mail:defaultpk@sandbox.invalid",
            pilot_invoice_date=PILOT_DATE,
            workflow_run_attempt=1,
        )

    sender_client.get.assert_not_awaited()
    sender_client.post.assert_not_awaited()
    receiver_client.get.assert_not_awaited()


@pytest.mark.parametrize("pilot_date", [None, "", "2026-02-30", "2026-08-06T00:00:00Z"])
async def test_invalid_pilot_date_blocks_before_provider_access(pilot_date):
    sender_client = SimpleNamespace(get=AsyncMock(), post=AsyncMock())
    receiver_client = SimpleNamespace(get=AsyncMock())

    with pytest.raises(SandboxFixtureBlocked):
        await prepare_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            buyer_alias="urn:mail:defaultpk@sandbox.invalid",
            pilot_invoice_date=pilot_date,
            workflow_run_attempt=1,
        )

    sender_client.get.assert_not_awaited()
    sender_client.post.assert_not_awaited()
    receiver_client.get.assert_not_awaited()


async def test_duplicate_workflow_attempt_blocks_before_provider_access():
    sender_client = SimpleNamespace(get=AsyncMock(), post=AsyncMock())
    receiver_client = SimpleNamespace(get=AsyncMock())

    with pytest.raises(SandboxFixtureBlocked, match="BLOCKED_DUPLICATE_FIXTURE_RUN_ATTEMPT"):
        await prepare_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            buyer_alias="urn:mail:defaultpk@sandbox.invalid",
            pilot_invoice_date=PILOT_DATE,
            workflow_run_attempt=2,
        )

    sender_client.get.assert_not_awaited()
    sender_client.post.assert_not_awaited()
    receiver_client.get.assert_not_awaited()


def _clients(*, sale_status: str = "SUCCESS", post_side_effect=None):
    async def sender_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": SELLER_TAX_NUMBER}
        return {"Status": sale_status}

    sender_post = AsyncMock(
        return_value={"UUID": PROVIDER_UUID} if post_side_effect is None else None,
        side_effect=post_side_effect,
    )
    sender_client = SimpleNamespace(get=AsyncMock(side_effect=sender_get), post=sender_post)
    receiver_client = SimpleNamespace(
        get=AsyncMock(
            return_value={
                "TaxNumber": BUYER_TAX_NUMBER,
                "Aliases": [{"Alias": "urn:mail:defaultpk@sandbox.invalid"}],
            }
        )
    )
    return sender_client, receiver_client


def _incoming_service(
    *,
    visible: bool,
    answer_code: str | None = "waitingForApproval",
    detail_answer_code: str | None = "waitingForApproval",
):
    items = (SimpleNamespace(invoice_number=INVOICE_NUMBER, provider_uuid=PROVIDER_UUID),) if visible else ()
    return SimpleNamespace(
        fetch_incoming_invoices=AsyncMock(return_value=SimpleNamespace(items=items)),
        fetch_incoming_invoice_detail=AsyncMock(
            return_value=SimpleNamespace(
                provider_uuid=PROVIDER_UUID,
                invoice_number=INVOICE_NUMBER,
                invoice_profile="TICARIFATURA",
                invoice_type="SATIS",
                answer_code=detail_answer_code,
            )
        ),
        fetch_incoming_invoice_status=AsyncMock(return_value=SimpleNamespace(status_code="SUCCEED", answer_code=answer_code)),
    )


async def _prepare(*, sale_status: str = "SUCCESS", visible: bool = True, post_side_effect=None):
    sender_client, receiver_client = _clients(sale_status=sale_status, post_side_effect=post_side_effect)
    incoming_service = _incoming_service(visible=visible)
    with patch("tests.nilvera_sandbox_fixture.NilveraIncomingService", return_value=incoming_service):
        result = await prepare_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            buyer_alias="urn:mail:defaultpk@sandbox.invalid",
            pilot_invoice_date=PILOT_DATE,
            workflow_run_attempt=1,
            outgoing_delays=(0,),
            incoming_delays=(0,),
            sleeper=AsyncMock(),
        )
    return result, sender_client, incoming_service


async def test_fixture_sends_at_most_one_provider_write():
    result, sender_client, _ = await _prepare()

    assert result.provider_write_count == 1
    assert result.provider_outcome == ProviderInvoiceOutcome.ACCEPTED
    sender_client.post.assert_awaited_once()
    _, kwargs = sender_client.post.await_args
    assert kwargs["retryable"] is False
    assert kwargs["stage"] == "SEND_MODEL"
    assert kwargs["json"]["EInvoice"]["InvoiceInfo"]["IssueDate"].startswith(PILOT_DATE)
    assert kwargs["json"]["EInvoice"]["InvoiceInfo"]["InvoiceProfile"] == "TICARIFATURA"
    assert kwargs["json"]["EInvoice"]["InvoiceInfo"]["InvoiceType"] == "SATIS"
    assert kwargs["json"]["EInvoice"]["InvoiceInfo"]["InvoiceSerieOrNumber"] == SANDBOX_FIXTURE_SERIES
    assert kwargs["json"]["EInvoice"]["InvoiceInfo"]["UUID"] == PROVIDER_UUID


async def test_fixture_alias_mismatch_blocks_before_provider_write():
    sender_client, receiver_client = _clients()
    receiver_client.get = AsyncMock(
        return_value={
            "TaxNumber": BUYER_TAX_NUMBER,
            "Aliases": [{"Alias": "urn:mail:differentpk@sandbox.invalid"}],
        }
    )

    with pytest.raises(SandboxFixtureBlocked, match="BLOCKED_RECEIVER_ALIAS_OWNERSHIP_MISMATCH") as exc_info:
        await prepare_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            buyer_alias="urn:mail:defaultpk@sandbox.invalid",
            pilot_invoice_date=PILOT_DATE,
            workflow_run_attempt=1,
        )

    assert exc_info.value.provider_write_count == 0
    sender_client.post.assert_not_awaited()


async def test_receiver_owned_alias_selection_uses_intersection_without_logging_alias(caplog):
    matching_alias = "urn:mail:receiverpk@sandbox.invalid"
    client = SimpleNamespace(
        get=AsyncMock(
            return_value={
                "Aliases": [{"Alias": matching_alias}],
            }
        )
    )

    selected = await select_company_owned_alias(
        client,
        ("urn:mail:otherpk@sandbox.invalid", matching_alias),
    )

    assert selected == matching_alias
    assert matching_alias not in caplog.text


async def test_fixture_response_uuid_mismatch_blocks_without_second_write():
    sender_client, receiver_client = _clients()
    sender_client.post = AsyncMock(return_value={"UUID": "123e4567-e89b-12d3-a456-426614174000"})

    with pytest.raises(SandboxFixtureBlocked, match="BLOCKED_FIXTURE_UUID_MISMATCH") as exc_info:
        await prepare_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            buyer_alias="urn:mail:defaultpk@sandbox.invalid",
            pilot_invoice_date=PILOT_DATE,
            workflow_run_attempt=1,
            sleeper=AsyncMock(),
        )

    assert exc_info.value.provider_write_count == 1
    assert exc_info.value.write_disposition == AMBIGUOUS_WRITE
    sender_client.post.assert_awaited_once()


async def test_fixture_timeout_does_not_retry_provider_write():
    sender_client, receiver_client = _clients(post_side_effect=NilveraTimeoutError("provider timeout"))

    with pytest.raises(SandboxFixtureBlocked, match="BLOCKED_FIXTURE_WRITE_OUTCOME_UNKNOWN") as exc_info:
        await prepare_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            buyer_alias="urn:mail:defaultpk@sandbox.invalid",
            pilot_invoice_date=PILOT_DATE,
            workflow_run_attempt=1,
            sleeper=AsyncMock(),
        )

    assert exc_info.value.provider_write_count == 1
    assert exc_info.value.failure_stage == "SEND_MODEL"
    assert exc_info.value.http_status_class is None
    assert exc_info.value.exception_type == "NilveraTimeoutError"
    assert exc_info.value.write_disposition == AMBIGUOUS_WRITE
    sender_client.post.assert_awaited_once()


async def test_fixture_validation_rejection_is_definitive_and_sanitized():
    error = NilveraValidationError(
        "provider rejected fixture",
        http_status=400,
        provider_code="MODEL_VALIDATION_FAILED",
    )
    sender_client, receiver_client = _clients(post_side_effect=error)

    with pytest.raises(SandboxFixtureFailed, match="FIXTURE_VALIDATION_REJECTED") as exc_info:
        await prepare_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            buyer_alias="urn:mail:defaultpk@sandbox.invalid",
            pilot_invoice_date=PILOT_DATE,
            workflow_run_attempt=1,
            sleeper=AsyncMock(),
        )

    assert exc_info.value.provider_write_count == 1
    assert exc_info.value.failure_stage == "SEND_MODEL"
    assert exc_info.value.http_status_class == "4xx"
    assert exc_info.value.provider_code == "MODEL_VALIDATION_FAILED"
    assert exc_info.value.exception_type == "NilveraValidationError"
    assert exc_info.value.write_disposition == DEFINITIVE_REJECTION
    sender_client.post.assert_awaited_once()


async def test_fixture_422_code_2004_is_definitive_with_safe_validation_issue_and_no_retry():
    support_detail = "Fatura Veritabanına Kaydedilemedi. Hata: TEST-INVOICE Numaralı Fatura '2026-03-23 | 2026-03-23 Tarihleri Arasında Olmalıdır.'"
    error = NilveraValidationError(
        "provider rejected fixture",
        http_status=422,
        provider_code="2004",
        description="Kayıt Başarısız.",
        detail=support_detail,
    )
    sender_client, receiver_client = _clients(post_side_effect=error)

    with pytest.raises(SandboxFixtureFailed, match="FIXTURE_VALIDATION_REJECTED") as exc_info:
        await prepare_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            buyer_alias="urn:mail:defaultpk@sandbox.invalid",
            pilot_invoice_date=PILOT_DATE,
            workflow_run_attempt=1,
            sleeper=AsyncMock(),
        )

    assert exc_info.value.http_status == 422
    assert exc_info.value.provider_code == "2004"
    assert exc_info.value.validation_issue == "FIELD=InvoiceInfo.IssueDate;REASON=DATE_OUT_OF_RANGE"
    assert exc_info.value.validation_detail == ("FIELD=InvoiceInfo.IssueDate;REASON=DATE_OUT_OF_RANGE;WINDOW_START=2026-03-23;WINDOW_END=2026-03-23")
    assert exc_info.value.classification == "VALIDATION_REJECTED"
    assert exc_info.value.write_disposition == DEFINITIVE_REJECTION
    assert exc_info.value.provider_write_count == 1
    sender_client.post.assert_awaited_once()


async def test_fixture_date_mismatch_blocks_with_zero_provider_writes():
    sender_client, receiver_client = _clients()
    identity = build_fixture_identity(year=2026, run_id=RUN_ID, hmac_key=HMAC_KEY)
    mismatched_payload = build_fixture_payload(
        fixture_identity=identity,
        hmac_key=HMAC_KEY,
        seller_tax_number=SELLER_TAX_NUMBER,
        buyer_tax_number=BUYER_TAX_NUMBER,
        buyer_alias="urn:mail:defaultpk@sandbox.invalid",
        issue_date=pilot_invoice_datetime("2026-08-07"),
    )

    with (
        patch("tests.nilvera_sandbox_fixture.build_fixture_payload", return_value=mismatched_payload),
        pytest.raises(SandboxFixtureBlocked, match="BLOCKED_FIXTURE_DATE_MISMATCH") as exc_info,
    ):
        await prepare_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            buyer_alias="urn:mail:defaultpk@sandbox.invalid",
            pilot_invoice_date=PILOT_DATE,
            workflow_run_attempt=1,
        )

    assert exc_info.value.provider_write_count == 0
    sender_client.post.assert_not_awaited()


async def test_fixture_drops_unsafe_provider_code_from_diagnostics():
    error = NilveraValidationError(
        "provider rejected fixture",
        http_status=422,
        provider_code="unsafe provider detail",
    )
    sender_client, receiver_client = _clients(post_side_effect=error)

    with pytest.raises(SandboxFixtureFailed) as exc_info:
        await prepare_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            buyer_alias="urn:mail:defaultpk@sandbox.invalid",
            pilot_invoice_date=PILOT_DATE,
            workflow_run_attempt=1,
            sleeper=AsyncMock(),
        )

    assert exc_info.value.provider_code is None
    assert exc_info.value.http_status_class == "4xx"


@pytest.mark.parametrize(
    "error, expected_type, expected_status_class",
    [
        (NilveraServerError("provider unavailable", http_status=500), "NilveraServerError", "5xx"),
        (NilveraApiError("invalid response"), "NilveraApiError", None),
    ],
)
async def test_fixture_ambiguous_send_failure_does_not_retry(error, expected_type, expected_status_class):
    sender_client, receiver_client = _clients(post_side_effect=error)

    with pytest.raises(SandboxFixtureBlocked, match="BLOCKED_FIXTURE_WRITE_OUTCOME_UNKNOWN") as exc_info:
        await prepare_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            buyer_alias="urn:mail:defaultpk@sandbox.invalid",
            pilot_invoice_date=PILOT_DATE,
            workflow_run_attempt=1,
            sleeper=AsyncMock(),
        )

    assert exc_info.value.provider_write_count == 1
    assert exc_info.value.http_status_class == expected_status_class
    assert exc_info.value.exception_type == expected_type
    assert exc_info.value.write_disposition == AMBIGUOUS_WRITE
    sender_client.post.assert_awaited_once()


async def test_fixture_rejected_result_is_failure():
    sender_client, receiver_client = _clients(sale_status="REJECTED")

    with pytest.raises(SandboxFixtureFailed, match="FIXTURE_PROVIDER_REJECTED"):
        await prepare_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            buyer_alias="urn:mail:defaultpk@sandbox.invalid",
            pilot_invoice_date=PILOT_DATE,
            workflow_run_attempt=1,
            outgoing_delays=(0,),
            sleeper=AsyncMock(),
        )

    sender_client.post.assert_awaited_once()


async def test_fixture_not_visible_on_receiver_is_blocked():
    with pytest.raises(SandboxFixtureBlocked, match="BLOCKED_FIXTURE_NOT_VISIBLE") as exc_info:
        await _prepare(visible=False)

    assert exc_info.value.provider_write_count == 1


async def test_read_only_reconciliation_finds_exact_outgoing_and_incoming_fixture():
    async def sender_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": SELLER_TAX_NUMBER}
        if path == NilveraEndpoints.LIST_SALE_INVOICES:
            return {"Content": [{"UUID": PROVIDER_UUID, "InvoiceNumber": INVOICE_NUMBER}]}
        if path == NilveraEndpoints.GET_SALE_INVOICE_STATUS.format(uuid=PROVIDER_UUID):
            return {"Status": "SUCCESS"}
        if path == NilveraEndpoints.GET_SALE_INVOICE_DETAIL.format(uuid=PROVIDER_UUID):
            return {
                "InvoiceNumber": INVOICE_NUMBER,
                "InvoiceProfile": "TICARIFATURA",
                "InvoiceType": "SATIS",
            }
        raise AssertionError("unexpected sender read")

    async def receiver_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": BUYER_TAX_NUMBER}
        return {"Content": [{"UUID": PROVIDER_UUID, "InvoiceNumber": INVOICE_NUMBER}]}

    sender_client = SimpleNamespace(get=AsyncMock(side_effect=sender_get))
    receiver_client = SimpleNamespace(get=AsyncMock(side_effect=receiver_get))
    incoming_service = _incoming_service(visible=True)

    with patch("tests.nilvera_sandbox_fixture.NilveraIncomingService", return_value=incoming_service):
        result = await reconcile_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            reference_time=NOW,
        )

    assert result.outgoing_result == FOUND
    assert result.provider_write_count == 0
    assert result.sender_match is True
    assert result.receiver_match is True
    assert result.match_count_class == MATCH_COUNT_ONE
    assert result.outgoing_outcome == ProviderInvoiceOutcome.ACCEPTED
    assert result.outgoing_detail_match is True
    assert result.receiver_visibility == FOUND
    assert result.receiver_detail_match is True
    assert result.receiver_status_ready is True
    assert result.receiver_status_answer_state == ANSWER_STATE_WAITING
    assert result.receiver_detail_answer_state == ANSWER_STATE_WAITING
    assert result.receiver_answered_automatically is False
    assert result.sender_page_count_class == PAGE_COUNT_ONE
    assert result.receiver_page_count_class == PAGE_COUNT_ONE
    assert not hasattr(sender_client, "post")
    assert not hasattr(receiver_client, "post")
    sale_list_call = next(call for call in sender_client.get.await_args_list if call.args[0] == NilveraEndpoints.LIST_SALE_INVOICES)
    assert sale_list_call.kwargs["params"]["StartDate"].startswith("2026-08-03")
    assert sale_list_call.kwargs["params"]["EndDate"].startswith("2026-08-09")
    assert sale_list_call.kwargs["params"]["DateFilterType"] == "CreatedDate"


@pytest.mark.parametrize(
    ("response", "expected_code", "expected_class"),
    [
        ({}, None, ENVELOPE_STATUS_NOT_AVAILABLE),
        ({"GIBCode": "1000"}, "1000", ENVELOPE_STATUS_PENDING),
        ({"GIBCode": 1200}, "1200", ENVELOPE_STATUS_PENDING),
        ({"GIBCode": "1220"}, "1220", ENVELOPE_STATUS_TARGET_RECEIVED),
        ({"GIBCode": "1300"}, "1300", ENVELOPE_STATUS_COMPLETED),
        ({"GIBCode": "1215"}, "1215", ENVELOPE_STATUS_FAILED),
        ({"GIBCode": "1230"}, "1230", ENVELOPE_STATUS_FAILED),
        ({"GIBCode": "1999"}, "1999", ENVELOPE_STATUS_UNKNOWN),
    ],
)
def test_envelope_status_parser_returns_only_safe_official_code_metadata(response, expected_code, expected_class):
    response.update(
        {
            "GIBDescription": "provider description must not be returned",
            "EnvelopeUUID": "provider identifier must not be returned",
        }
    )

    assert parse_envelope_status(response) == (expected_code, expected_class)


async def test_company_alias_ownership_returns_only_boolean_and_does_not_log_alias(caplog):
    expected_alias = "urn:mail:defaultpk@sandbox.invalid"
    client = SimpleNamespace(
        get=AsyncMock(
            return_value={
                "TaxNumber": BUYER_TAX_NUMBER,
                "Aliases": [{"Alias": expected_alias}],
            }
        )
    )

    assert await company_owns_alias(client, expected_alias) is True
    assert expected_alias not in caplog.text


async def test_delivery_diagnostics_distinguishes_alias_mismatch_from_purchase_absence():
    expected_alias = "urn:mail:defaultpk@sandbox.invalid"

    async def sender_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": SELLER_TAX_NUMBER}
        if path == NilveraEndpoints.LIST_SALE_INVOICES:
            return {"Content": [{"UUID": PROVIDER_UUID, "InvoiceNumber": INVOICE_NUMBER}]}
        if path == NilveraEndpoints.GET_SALE_INVOICE_DETAIL.format(uuid=PROVIDER_UUID):
            return {
                "InvoiceNumber": INVOICE_NUMBER,
                "InvoiceProfile": "TICARIFATURA",
                "InvoiceType": "SATIS",
            }
        if path == NilveraEndpoints.GET_SALE_INVOICE_STATUS.format(uuid=PROVIDER_UUID):
            return {"Status": "SUCCESS"}
        if path == NilveraEndpoints.GET_SALE_INVOICE_ENVELOPE_INFO.format(uuid=PROVIDER_UUID):
            return {"GIBCode": "1200"}
        raise AssertionError("unexpected sender read")

    async def receiver_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {
                "TaxNumber": BUYER_TAX_NUMBER,
                "Aliases": [{"Alias": "urn:mail:differentpk@sandbox.invalid"}],
            }
        return {"Content": []}

    sender_client = SimpleNamespace(get=AsyncMock(side_effect=sender_get))
    receiver_client = SimpleNamespace(get=AsyncMock(side_effect=receiver_get))
    incoming_service = _incoming_service(visible=False)
    incoming_service.fetch_incoming_invoice_detail.side_effect = NilveraNotFoundError(
        "not found",
        http_status=404,
    )
    taxpayer_service = SimpleNamespace(
        get_taxpayer_aliases=AsyncMock(
            return_value=SimpleNamespace(aliases=[expected_alias]),
        )
    )

    with (
        patch("tests.nilvera_sandbox_fixture.NilveraIncomingService", return_value=incoming_service),
        patch("tests.nilvera_sandbox_fixture.NilveraTaxpayerService", return_value=taxpayer_service),
    ):
        result = await reconcile_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            reference_time=NOW,
            delivery_diagnostics=True,
        )

    assert result.receiver_alias_match is False
    assert result.envelope_status_class == ENVELOPE_STATUS_PENDING
    assert result.envelope_gib_code == "1200"
    assert result.receiver_list_visible is False
    assert result.receiver_direct_lookup == DIRECT_LOOKUP_NOT_FOUND
    assert result.receiver_visibility == NOT_FOUND_OR_NOT_VISIBLE
    assert result.provider_write_count == 0


async def test_read_only_reconciliation_reports_automatic_answer_without_provider_write():
    async def sender_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": SELLER_TAX_NUMBER}
        if path == NilveraEndpoints.LIST_SALE_INVOICES:
            return {"Content": [{"UUID": PROVIDER_UUID, "InvoiceNumber": INVOICE_NUMBER}]}
        if path == NilveraEndpoints.GET_SALE_INVOICE_STATUS.format(uuid=PROVIDER_UUID):
            return {"Status": "SUCCESS"}
        if path == NilveraEndpoints.GET_SALE_INVOICE_DETAIL.format(uuid=PROVIDER_UUID):
            return {
                "InvoiceNumber": INVOICE_NUMBER,
                "InvoiceProfile": "TICARIFATURA",
                "InvoiceType": "SATIS",
            }
        raise AssertionError("unexpected sender read")

    receiver_client = SimpleNamespace(
        get=AsyncMock(
            side_effect=[
                {"TaxNumber": BUYER_TAX_NUMBER},
                {"Content": [{"UUID": PROVIDER_UUID, "InvoiceNumber": INVOICE_NUMBER}]},
            ]
        )
    )
    sender_client = SimpleNamespace(get=AsyncMock(side_effect=sender_get))
    incoming_service = _incoming_service(
        visible=True,
        answer_code="documentAnsweredAutomatically",
        detail_answer_code="documentAnsweredAutomatically",
    )

    with patch("tests.nilvera_sandbox_fixture.NilveraIncomingService", return_value=incoming_service):
        result = await reconcile_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            reference_time=NOW,
        )

    assert result.receiver_status_answer_state == ANSWER_STATE_AUTOMATIC
    assert result.receiver_detail_answer_state == ANSWER_STATE_AUTOMATIC
    assert result.receiver_answered_automatically is True
    assert result.provider_write_count == 0
    assert not hasattr(sender_client, "post")
    assert not hasattr(receiver_client, "post")


async def test_terminal_answer_diagnostics_reads_safe_purchase_history_without_write():
    expected_alias = "urn:mail:defaultpk@sandbox.invalid"

    async def sender_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": SELLER_TAX_NUMBER}
        if path == NilveraEndpoints.LIST_SALE_INVOICES:
            return {"Content": [{"UUID": PROVIDER_UUID, "InvoiceNumber": INVOICE_NUMBER}]}
        if path == NilveraEndpoints.GET_SALE_INVOICE_DETAIL.format(uuid=PROVIDER_UUID):
            return {
                "InvoiceNumber": INVOICE_NUMBER,
                "InvoiceProfile": "TICARIFATURA",
                "InvoiceType": "SATIS",
            }
        if path == NilveraEndpoints.GET_SALE_INVOICE_STATUS.format(uuid=PROVIDER_UUID):
            return {"Status": "SUCCESS"}
        if path == NilveraEndpoints.GET_SALE_INVOICE_ENVELOPE_INFO.format(uuid=PROVIDER_UUID):
            return {"GIBCode": "1300"}
        raise AssertionError("unexpected sender read")

    async def receiver_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {
                "TaxNumber": BUYER_TAX_NUMBER,
                "Aliases": [{"Alias": expected_alias}],
            }
        if path == NilveraEndpoints.LIST_PURCHASE_INVOICES:
            return {"Content": [{"UUID": PROVIDER_UUID, "InvoiceNumber": INVOICE_NUMBER}]}
        if path == NilveraEndpoints.GET_PURCHASE_INVOICE_HISTORIES.format(uuid=PROVIDER_UUID):
            return [{"Description": "Approved", "UserName": "system"}]
        raise AssertionError("unexpected receiver read")

    sender_client = SimpleNamespace(get=AsyncMock(side_effect=sender_get))
    receiver_client = SimpleNamespace(get=AsyncMock(side_effect=receiver_get))
    incoming_service = _incoming_service(visible=True, answer_code="approved", detail_answer_code="approved")
    taxpayer_service = SimpleNamespace(get_taxpayer_aliases=AsyncMock(return_value=SimpleNamespace(aliases=[expected_alias])))

    with (
        patch("tests.nilvera_sandbox_fixture.NilveraIncomingService", return_value=incoming_service),
        patch("tests.nilvera_sandbox_fixture.NilveraTaxpayerService", return_value=taxpayer_service),
    ):
        result = await reconcile_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            reference_time=NOW,
            delivery_diagnostics=True,
        )

    assert result.history_event_count_class == HISTORY_COUNT_ONE
    assert result.history_answer_event_class == ANSWER_STATE_APPROVED
    assert result.history_actor_class == HISTORY_ACTOR_SYSTEM
    assert result.provider_write_count == 0
    assert not hasattr(sender_client, "post")
    assert not hasattr(receiver_client, "post")


async def test_delivery_diagnostics_detects_direct_detail_when_purchase_list_lags():
    expected_alias = "urn:mail:defaultpk@sandbox.invalid"

    async def sender_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": SELLER_TAX_NUMBER}
        if path == NilveraEndpoints.LIST_SALE_INVOICES:
            return {"Content": [{"UUID": PROVIDER_UUID, "InvoiceNumber": INVOICE_NUMBER}]}
        if path == NilveraEndpoints.GET_SALE_INVOICE_DETAIL.format(uuid=PROVIDER_UUID):
            return {
                "InvoiceNumber": INVOICE_NUMBER,
                "InvoiceProfile": "TICARIFATURA",
                "InvoiceType": "SATIS",
            }
        if path == NilveraEndpoints.GET_SALE_INVOICE_STATUS.format(uuid=PROVIDER_UUID):
            return {"Status": "SUCCESS"}
        if path == NilveraEndpoints.GET_SALE_INVOICE_ENVELOPE_INFO.format(uuid=PROVIDER_UUID):
            return {"GIBCode": "1300"}
        raise AssertionError("unexpected sender read")

    async def receiver_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {
                "TaxNumber": BUYER_TAX_NUMBER,
                "Aliases": [{"Alias": expected_alias}],
            }
        return {"Content": []}

    sender_client = SimpleNamespace(get=AsyncMock(side_effect=sender_get))
    receiver_client = SimpleNamespace(get=AsyncMock(side_effect=receiver_get))
    incoming_service = _incoming_service(visible=False)
    taxpayer_service = SimpleNamespace(
        get_taxpayer_aliases=AsyncMock(
            return_value=SimpleNamespace(
                aliases=[
                    "urn:mail:otherpk@sandbox.invalid",
                    expected_alias,
                ],
            ),
        )
    )

    with (
        patch("tests.nilvera_sandbox_fixture.NilveraIncomingService", return_value=incoming_service),
        patch("tests.nilvera_sandbox_fixture.NilveraTaxpayerService", return_value=taxpayer_service),
    ):
        result = await reconcile_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            reference_time=NOW,
            delivery_diagnostics=True,
        )

    assert result.receiver_alias_match is True
    assert result.envelope_status_class == ENVELOPE_STATUS_COMPLETED
    assert result.envelope_gib_code == "1300"
    assert result.receiver_list_visible is False
    assert result.receiver_direct_lookup == DIRECT_LOOKUP_FOUND
    assert result.receiver_visibility == FOUND
    assert result.receiver_status_ready is True
    assert result.provider_write_count == 0


async def test_read_only_reconciliation_blocks_company_mismatch_before_list_queries():
    sender_client = SimpleNamespace(get=AsyncMock(return_value={"TaxNumber": SELLER_TAX_NUMBER}))
    receiver_client = SimpleNamespace(get=AsyncMock(return_value={"TaxNumber": "3333333333"}))

    with pytest.raises(SandboxFixtureBlocked, match="BLOCKED_SANDBOX_COMPANY_MISMATCH") as exc_info:
        await reconcile_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            reference_time=NOW,
        )

    assert exc_info.value.sender_match is True
    assert exc_info.value.receiver_match is False
    sender_client.get.assert_awaited_once_with(NilveraEndpoints.GET_COMPANY)
    receiver_client.get.assert_awaited_once_with(NilveraEndpoints.GET_COMPANY)


async def test_read_only_reconciliation_reports_only_safe_query_failure_metadata():
    error = NilveraValidationError(
        "provider rejected query",
        http_status=400,
        provider_code="QUERY_RANGE_INVALID",
    )

    async def sender_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": SELLER_TAX_NUMBER}
        raise error

    sender_client = SimpleNamespace(get=AsyncMock(side_effect=sender_get))
    receiver_client = SimpleNamespace(get=AsyncMock(return_value={"TaxNumber": BUYER_TAX_NUMBER}))

    with pytest.raises(SandboxFixtureBlocked, match="BLOCKED_FIXTURE_RECONCILIATION_QUERY") as exc_info:
        await reconcile_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            reference_time=NOW,
        )

    assert exc_info.value.failure_stage == "SENDER_SALE_LIST"
    assert exc_info.value.http_status == 400
    assert exc_info.value.http_status_class == "4xx"
    assert exc_info.value.provider_code == "QUERY_RANGE_INVALID"
    assert exc_info.value.exception_type == "NilveraValidationError"
    assert exc_info.value.sender_match is True
    assert exc_info.value.receiver_match is True


@pytest.mark.parametrize(
    ("status_code", "error_type"),
    [
        (400, NilveraValidationError),
        (401, NilveraAuthError),
        (403, NilveraAuthError),
        (404, NilveraNotFoundError),
    ],
)
async def test_receiver_purchase_error_preserves_exact_safe_classification(status_code, error_type):
    error = error_type(
        "provider rejected receiver purchase query",
        http_status=status_code,
        provider_code="SAFE_PROVIDER_CODE",
    )

    async def sender_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": SELLER_TAX_NUMBER}
        return {"Content": []}

    async def receiver_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": BUYER_TAX_NUMBER}
        raise error

    sender_client = SimpleNamespace(get=AsyncMock(side_effect=sender_get))
    receiver_client = SimpleNamespace(get=AsyncMock(side_effect=receiver_get))

    with pytest.raises(SandboxFixtureBlocked, match="BLOCKED_FIXTURE_RECONCILIATION_QUERY") as exc_info:
        await reconcile_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            reference_time=NOW,
        )

    assert exc_info.value.failure_stage == "RECEIVER_PURCHASE_LIST"
    assert exc_info.value.http_status == status_code
    assert exc_info.value.http_status_class == "4xx"
    assert exc_info.value.provider_code == "SAFE_PROVIDER_CODE"
    assert exc_info.value.exception_type == error_type.__name__
    assert exc_info.value.sender_match is True
    assert exc_info.value.receiver_match is True


async def test_read_only_reconciliation_reports_not_found_without_claiming_absence():
    async def sender_get(path, **kwargs):
        return {"TaxNumber": SELLER_TAX_NUMBER} if path == NilveraEndpoints.GET_COMPANY else {"Content": []}

    async def receiver_get(path, **kwargs):
        return {"TaxNumber": BUYER_TAX_NUMBER} if path == NilveraEndpoints.GET_COMPANY else {"Content": []}

    sender_client = SimpleNamespace(get=AsyncMock(side_effect=sender_get))
    receiver_client = SimpleNamespace(get=AsyncMock(side_effect=receiver_get))

    result = await reconcile_incoming_commercial_fixture(
        sender_client=sender_client,
        receiver_client=receiver_client,
        sender_key=SENDER_KEY,
        receiver_key=RECEIVER_KEY,
        hmac_key=HMAC_KEY,
        run_id=RUN_ID,
        seller_tax_number=SELLER_TAX_NUMBER,
        buyer_tax_number=BUYER_TAX_NUMBER,
        reference_time=NOW,
    )

    assert result.outgoing_result == NOT_FOUND_OR_NOT_VISIBLE
    assert result.provider_write_count == 0
    assert result.match_count_class == MATCH_COUNT_ZERO
    assert result.outgoing_outcome is None
    assert result.receiver_visibility == NOT_FOUND_OR_NOT_VISIBLE
    assert result.receiver_status_ready is None
    assert sender_client.get.await_count == 2
    assert receiver_client.get.await_count == 2
    purchase_call = next(call for call in receiver_client.get.await_args_list if call.args[0] == NilveraEndpoints.LIST_PURCHASE_INVOICES)
    assert set(purchase_call.kwargs["params"]) == {
        "StartDate",
        "EndDate",
        "DateFilterType",
        "SortColumn",
        "SortType",
        "Page",
        "PageSize",
    }
    assert purchase_call.kwargs["params"]["Page"] == "1"
    assert purchase_call.kwargs["params"]["PageSize"] == "100"


async def test_read_only_reconciliation_stops_on_multiple_exact_matches():
    identity = build_fixture_identity(year=NOW.year, run_id=RUN_ID, hmac_key=HMAC_KEY)
    second_uuid = "223e4567-e89b-12d3-a456-426614174000"

    async def sender_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": SELLER_TAX_NUMBER}
        return {
            "Content": [
                {"UUID": PROVIDER_UUID, "InvoiceNumber": identity},
                {"UUID": second_uuid, "InvoiceNumber": identity},
            ]
        }

    async def receiver_get(path, **kwargs):
        return {"TaxNumber": BUYER_TAX_NUMBER} if path == NilveraEndpoints.GET_COMPANY else {"Content": []}

    sender_client = SimpleNamespace(get=AsyncMock(side_effect=sender_get))
    receiver_client = SimpleNamespace(get=AsyncMock(side_effect=receiver_get))

    with pytest.raises(SandboxFixtureBlocked, match="CONFLICT_FIXTURE_RECONCILIATION"):
        await reconcile_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            reference_time=NOW,
        )


async def test_read_only_reconciliation_scans_all_pages_to_find_exact_fixture():
    async def sender_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": SELLER_TAX_NUMBER}
        if path == NilveraEndpoints.LIST_SALE_INVOICES:
            page = int(kwargs["params"]["Page"])
            content = [{"UUID": PROVIDER_UUID, "InvoiceNumber": INVOICE_NUMBER}] if page == 2 else []
            return {"TotalPages": 2, "Content": content}
        if path == NilveraEndpoints.GET_SALE_INVOICE_DETAIL.format(uuid=PROVIDER_UUID):
            return {
                "InvoiceNumber": INVOICE_NUMBER,
                "InvoiceProfile": "TICARIFATURA",
                "InvoiceType": "SATIS",
            }
        if path == NilveraEndpoints.GET_SALE_INVOICE_STATUS.format(uuid=PROVIDER_UUID):
            return {"Status": "SUCCESS"}
        raise AssertionError("unexpected sender read")

    async def receiver_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": BUYER_TAX_NUMBER}
        page = int(kwargs["params"]["Page"])
        content = [{"UUID": PROVIDER_UUID, "InvoiceNumber": INVOICE_NUMBER}] if page == 3 else []
        return {"TotalPages": 3, "Content": content}

    sender_delegate = SimpleNamespace(get=AsyncMock(side_effect=sender_get), last_http_status=200)
    receiver_delegate = SimpleNamespace(get=AsyncMock(side_effect=receiver_get), last_http_status=200)
    sender_client = ReadOnlySandboxClient(sender_delegate)
    receiver_client = ReadOnlySandboxClient(receiver_delegate)

    with patch("tests.nilvera_sandbox_fixture.NilveraIncomingService", return_value=_incoming_service(visible=True)):
        result = await reconcile_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            reference_time=NOW,
        )

    assert result.match_count_class == MATCH_COUNT_ONE
    assert result.receiver_visibility == FOUND
    assert result.sender_page_count_class == PAGE_COUNT_TWO_TO_FIVE
    assert result.receiver_page_count_class == PAGE_COUNT_TWO_TO_FIVE
    assert result.http_status == 200
    sender_pages = [call.kwargs["params"]["Page"] for call in sender_delegate.get.await_args_list if call.args[0] == NilveraEndpoints.LIST_SALE_INVOICES]
    receiver_pages = [call.kwargs["params"]["Page"] for call in receiver_delegate.get.await_args_list if call.args[0] == NilveraEndpoints.LIST_PURCHASE_INVOICES]
    assert sender_pages == ["1", "2"]
    assert receiver_pages == ["1", "2", "3"]


async def test_read_only_reconciliation_uses_narrowed_detail_fallback_when_tag_field_is_absent():
    identity = build_fixture_identity(year=NOW.year, run_id=RUN_ID, hmac_key=HMAC_KEY)

    async def sender_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": SELLER_TAX_NUMBER}
        if path == NilveraEndpoints.LIST_SALE_INVOICES:
            return {
                "Content": [
                    {
                        "UUID": PROVIDER_UUID,
                        "InvoiceProfile": "TICARIFATURA",
                        "InvoiceType": "SATIS",
                        "BuyerTaxNumber": BUYER_TAX_NUMBER,
                    }
                ]
            }
        if path == NilveraEndpoints.GET_SALE_INVOICE_DETAIL.format(uuid=PROVIDER_UUID):
            return {
                "InvoiceNumber": identity,
                "InvoiceProfile": "TICARIFATURA",
                "InvoiceType": "SATIS",
            }
        if path == NilveraEndpoints.GET_SALE_INVOICE_STATUS.format(uuid=PROVIDER_UUID):
            return {"Status": "SUCCESS"}
        raise AssertionError("unexpected sender read")

    async def receiver_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": BUYER_TAX_NUMBER}
        return {
            "Content": [
                {
                    "UUID": PROVIDER_UUID,
                    "InvoiceProfile": "TICARIFATURA",
                    "InvoiceType": "SATIS",
                    "SenderTaxNumber": SELLER_TAX_NUMBER,
                }
            ]
        }

    sender_client = SimpleNamespace(get=AsyncMock(side_effect=sender_get))
    receiver_client = SimpleNamespace(get=AsyncMock(side_effect=receiver_get))
    incoming_service = _incoming_service(visible=True)

    with patch("tests.nilvera_sandbox_fixture.NilveraIncomingService", return_value=incoming_service):
        result = await reconcile_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            reference_time=NOW,
        )

    assert result.match_count_class == MATCH_COUNT_ONE
    assert result.receiver_visibility == FOUND
    incoming_service.fetch_incoming_invoice_detail.assert_awaited_once_with(PROVIDER_UUID)
    assert all(call.args[0] != NilveraEndpoints.SEND_ANSWER for call in sender_client.get.await_args_list)
    assert all(call.args[0] != NilveraEndpoints.SEND_ANSWER for call in receiver_client.get.await_args_list)


async def test_read_only_reconciliation_blocks_before_partial_scan_exceeds_page_limit():
    async def sender_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": SELLER_TAX_NUMBER}
        return {"TotalPages": RECONCILIATION_MAX_PAGES + 1, "Content": []}

    sender_delegate = SimpleNamespace(get=AsyncMock(side_effect=sender_get), last_http_status=200)
    receiver_delegate = SimpleNamespace(
        get=AsyncMock(return_value={"TaxNumber": BUYER_TAX_NUMBER}),
        last_http_status=200,
    )

    with pytest.raises(SandboxFixtureBlocked, match="BLOCKED_RECONCILIATION_PAGE_LIMIT") as exc_info:
        await reconcile_incoming_commercial_fixture(
            sender_client=ReadOnlySandboxClient(sender_delegate),
            receiver_client=ReadOnlySandboxClient(receiver_delegate),
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            reference_time=NOW,
        )

    assert exc_info.value.sender_page_count_class == PAGE_COUNT_ONE
    assert exc_info.value.receiver_page_count_class is None
    assert exc_info.value.http_status == 200
    assert sender_delegate.get.await_count == 2


async def test_read_only_reconciliation_treats_malformed_candidate_detail_as_blocked():
    async def sender_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": SELLER_TAX_NUMBER}
        if path == NilveraEndpoints.LIST_SALE_INVOICES:
            return {
                "Content": [
                    {
                        "UUID": PROVIDER_UUID,
                        "InvoiceProfile": "TICARIFATURA",
                        "InvoiceType": "SATIS",
                        "BuyerTaxNumber": BUYER_TAX_NUMBER,
                    }
                ]
            }
        return {"unexpected": "detail-shape"}

    async def receiver_get(path, **kwargs):
        if path == NilveraEndpoints.GET_COMPANY:
            return {"TaxNumber": BUYER_TAX_NUMBER}
        return {"Content": []}

    sender_client = SimpleNamespace(get=AsyncMock(side_effect=sender_get))
    receiver_client = SimpleNamespace(get=AsyncMock(side_effect=receiver_get))

    with pytest.raises(SandboxFixtureBlocked, match="BLOCKED_FIXTURE_RECONCILIATION_PARSE"):
        await reconcile_incoming_commercial_fixture(
            sender_client=sender_client,
            receiver_client=receiver_client,
            sender_key=SENDER_KEY,
            receiver_key=RECEIVER_KEY,
            hmac_key=HMAC_KEY,
            run_id=RUN_ID,
            seller_tax_number=SELLER_TAX_NUMBER,
            buyer_tax_number=BUYER_TAX_NUMBER,
            reference_time=NOW,
        )
