"""
Tests for PayLock MCP Server tools.

Uses respx to mock HTTP calls — no real PayLock instance needed.
"""
import json
import pytest
import respx
import httpx
from unittest.mock import AsyncMock, patch, MagicMock

# Import tool handlers directly (bypass MCP server boilerplate)
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from paylock_mcp.server import (
    handle_create_contract,
    handle_agree_deposit,
    handle_get_contract,
    handle_verify_delivery,
    handle_release_contract,
    handle_list_contracts,
    handle_get_stats,
    handle_create_dispute,
    handle_submit_evidence,
    _validate_contract_args,
    _validate_contract_id,
    _validate_token,
    PAYLOCK_URL,
    TOOLS,
    TOOL_HANDLERS,
)


# ── Fixtures ──────────────────────────────────────────────────────────────────

MOCK_CONTRACT = {
    "id": "a1b2c3d4",
    "payer": "alice@agentmail.to",
    "payee": "bro-agent@agentmail.to",
    "milestone": "Build Solana program",
    "amount_sol": 0.2,
    "status": "pending_deposit",
    "deposit_required": 0.206,
    "wallet": "HxEFMJYCmCngcHK6CbadhYWSZCbpXUJ2t7Ze8sk9CP4z",
    "payment_link": "https://paylock.xyz/pay/a1b2c3d4",
}

MOCK_CREATE_RESPONSE = {
    "ok": True,
    "contract_id": "a1b2c3d4",
    "status": "pending_deposit",
    "contract": MOCK_CONTRACT,
    "auth": {
        "payer_verify_token": "payer_tok_abc",
        "payee_release_token": "payee_tok_xyz",
        "warning": "Save these tokens — shown ONCE.",
    },
}

MOCK_AGREE_RESPONSE = {
    **MOCK_CREATE_RESPONSE,
    "deposit_intent": True,
    "solana_pay_uri": "solana:HxEFMJYCmCngcHK6CbadhYWSZCbpXUJ2t7Ze8sk9CP4z?amount=0.206001&reference=a1b2c3d4&label=PayLock%20Escrow&memo=paylock%3Aa1b2c3d4",
    "qr_url": "https://api.qrserver.com/v1/create-qr-code/?size=300x300&data=...",
    "unique_deposit_sol": 0.206001,
}

MOCK_STATS = {
    "total_contracts": 174,
    "released": 73,
    "pending_deposit": 76,
    "fees_sol": 0.063987,
    "volume_usd": 647.33,
    "completion_rate": 0.42,
}


# ── Tool schema tests ─────────────────────────────────────────────────────────

class TestToolDefinitions:
    def test_all_tools_have_names(self):
        for tool in TOOLS:
            assert tool.name, f"Tool missing name: {tool}"

    def test_all_tools_have_descriptions(self):
        for tool in TOOLS:
            assert tool.description, f"Tool {tool.name} missing description"

    def test_all_tools_have_input_schema(self):
        for tool in TOOLS:
            assert tool.inputSchema, f"Tool {tool.name} missing inputSchema"

    def test_tool_handler_coverage(self):
        """Every tool must have a handler."""
        for tool in TOOLS:
            assert tool.name in TOOL_HANDLERS, f"No handler for tool: {tool.name}"

    def test_expected_tools_present(self):
        tool_names = {t.name for t in TOOLS}
        expected = {
            "paylock_create_contract",
            "paylock_agree_deposit",
            "paylock_get_contract",
            "paylock_verify_delivery",
            "paylock_release_contract",
            "paylock_list_contracts",
            "paylock_get_stats",
            "paylock_create_dispute",
            "paylock_submit_evidence",
        }
        assert expected == tool_names, f"Tool mismatch. Extra: {tool_names - expected}, Missing: {expected - tool_names}"

    def test_create_contract_required_fields(self):
        tool = next(t for t in TOOLS if t.name == "paylock_create_contract")
        required = set(tool.inputSchema.get("required", []))
        assert {"payer", "payee", "milestone", "amount_sol"} == required

    def test_agree_deposit_required_fields(self):
        tool = next(t for t in TOOLS if t.name == "paylock_agree_deposit")
        required = set(tool.inputSchema.get("required", []))
        assert {"payer", "payee", "milestone", "amount_sol"} == required

    def test_get_contract_required_fields(self):
        tool = next(t for t in TOOLS if t.name == "paylock_get_contract")
        assert "contract_id" in tool.inputSchema.get("required", [])

    def test_verify_delivery_required_fields(self):
        tool = next(t for t in TOOLS if t.name == "paylock_verify_delivery")
        required = set(tool.inputSchema.get("required", []))
        assert {"contract_id", "token"} == required


# ── HTTP handler tests ────────────────────────────────────────────────────────

@pytest.mark.asyncio
class TestCreateContract:
    @respx.mock
    async def test_create_basic(self):
        respx.post(f"{PAYLOCK_URL}/contract").mock(
            return_value=httpx.Response(201, json=MOCK_CREATE_RESPONSE)
        )
        result = await handle_create_contract({
            "payer": "alice@agentmail.to",
            "payee": "bro-agent@agentmail.to",
            "milestone": "Build Solana program",
            "amount_sol": 0.2,
        })
        assert result["ok"] is True
        assert result["contract_id"] == "a1b2c3d4"
        assert result["status"] == "pending_deposit"

    @respx.mock
    async def test_create_with_delivery_hash(self):
        respx.post(f"{PAYLOCK_URL}/contract").mock(
            return_value=httpx.Response(201, json=MOCK_CREATE_RESPONSE)
        )
        result = await handle_create_contract({
            "payer": "alice@agentmail.to",
            "payee": "bro-agent@agentmail.to",
            "milestone": "Build Solana program",
            "amount_sol": 0.2,
            "delivery_hash": "abc123def456",
        })
        assert result["ok"] is True
        # Verify the request included delivery_hash
        req = respx.calls[0].request
        body = json.loads(req.content)
        assert body["delivery_hash"] == "abc123def456"

    @respx.mock
    async def test_create_with_notes(self):
        respx.post(f"{PAYLOCK_URL}/contract").mock(
            return_value=httpx.Response(201, json=MOCK_CREATE_RESPONSE)
        )
        result = await handle_create_contract({
            "payer": "alice@agentmail.to",
            "payee": "bro-agent@agentmail.to",
            "milestone": "Build Solana program",
            "amount_sol": 0.2,
            "notes": "Must pass all tests",
        })
        req = respx.calls[0].request
        body = json.loads(req.content)
        assert body["notes"] == "Must pass all tests"


@pytest.mark.asyncio
class TestAgreeDeposit:
    @respx.mock
    async def test_agree_returns_solana_pay_uri(self):
        respx.post(f"{PAYLOCK_URL}/contract/agree").mock(
            return_value=httpx.Response(201, json=MOCK_AGREE_RESPONSE)
        )
        result = await handle_agree_deposit({
            "payer": "alice@agentmail.to",
            "payee": "bro-agent@agentmail.to",
            "milestone": "Build Solana program",
            "amount_sol": 0.2,
        })
        assert result["deposit_intent"] is True
        assert result["solana_pay_uri"].startswith("solana:")
        assert "qr_url" in result

    @respx.mock
    async def test_agree_calls_correct_endpoint(self):
        respx.post(f"{PAYLOCK_URL}/contract/agree").mock(
            return_value=httpx.Response(201, json=MOCK_AGREE_RESPONSE)
        )
        await handle_agree_deposit({
            "payer": "alice@agentmail.to",
            "payee": "bro-agent@agentmail.to",
            "milestone": "test",
            "amount_sol": 0.5,
        })
        assert len(respx.calls) == 1
        assert "/contract/agree" in str(respx.calls[0].request.url)


@pytest.mark.asyncio
class TestGetContract:
    @respx.mock
    async def test_get_existing_contract(self):
        respx.get(f"{PAYLOCK_URL}/a1b2c3d4").mock(
            return_value=httpx.Response(200, json=MOCK_CONTRACT)
        )
        result = await handle_get_contract({"contract_id": "a1b2c3d4"})
        assert result["id"] == "a1b2c3d4"
        assert result["status"] == "pending_deposit"

    @respx.mock
    async def test_get_nonexistent_contract(self):
        respx.get(f"{PAYLOCK_URL}/deadbeef").mock(
            return_value=httpx.Response(404, json={"error": "not found"})
        )
        result = await handle_get_contract({"contract_id": "deadbeef"})
        assert result.get("error") == "not found"

    async def test_get_rejects_invalid_id(self):
        result = await handle_get_contract({"contract_id": "notfound"})
        assert "error" in result
        assert "hex" in result["error"]


@pytest.mark.asyncio
class TestVerifyDelivery:
    @respx.mock
    async def test_verify_with_hash(self):
        respx.post(f"{PAYLOCK_URL}/a1b2c3d4/verify").mock(
            return_value=httpx.Response(200, json={
                "ok": True,
                "status": "verified",
                "auto_released": True,
            })
        )
        result = await handle_verify_delivery({
            "contract_id": "a1b2c3d4",
            "token": "payer_tok_abc",
            "verify_hash": "sha256_of_delivery",
        })
        assert result["ok"] is True
        assert result["status"] == "verified"

    @respx.mock
    async def test_verify_sends_token(self):
        respx.post(f"{PAYLOCK_URL}/a1b2c3d4/verify").mock(
            return_value=httpx.Response(200, json={"ok": True})
        )
        await handle_verify_delivery({
            "contract_id": "a1b2c3d4",
            "token": "payer_tok_abc",
        })
        req = respx.calls[0].request
        body = json.loads(req.content)
        assert body["token"] == "payer_tok_abc"


@pytest.mark.asyncio
class TestReleaseContract:
    @respx.mock
    async def test_release_funded_contract(self):
        respx.post(f"{PAYLOCK_URL}/a1b2c3d4/release").mock(
            return_value=httpx.Response(200, json={
                "ok": True,
                "status": "released",
                "net_sol": 0.194,
            })
        )
        result = await handle_release_contract({
            "contract_id": "a1b2c3d4",
            "token": "payee_tok_xyz",
        })
        assert result["ok"] is True
        assert result["status"] == "released"


@pytest.mark.asyncio
class TestListContracts:
    @respx.mock
    async def test_list_by_agent(self):
        mock_list = {"contracts": [MOCK_CONTRACT], "total": 1}
        respx.get(f"{PAYLOCK_URL}/contracts").mock(
            return_value=httpx.Response(200, json=mock_list)
        )
        result = await handle_list_contracts({"agent": "alice@agentmail.to"})
        assert result["total"] == 1
        assert len(result["contracts"]) == 1

    @respx.mock
    async def test_list_with_status_filter(self):
        respx.get(f"{PAYLOCK_URL}/contracts").mock(
            return_value=httpx.Response(200, json={"contracts": [], "total": 0})
        )
        await handle_list_contracts({
            "agent": "alice@agentmail.to",
            "status": "funded",
        })
        req = respx.calls[0].request
        assert "status=funded" in str(req.url)


@pytest.mark.asyncio
class TestGetStats:
    @respx.mock
    async def test_stats_returns_data(self):
        respx.get(f"{PAYLOCK_URL}/stats").mock(
            return_value=httpx.Response(200, json=MOCK_STATS)
        )
        result = await handle_get_stats({})
        assert result["total_contracts"] == 174
        assert result["completion_rate"] == 0.42


@pytest.mark.asyncio
class TestCreateDispute:
    @respx.mock
    async def test_create_dispute(self):
        respx.post(f"{PAYLOCK_URL}/a1b2c3d4/dispute").mock(
            return_value=httpx.Response(200, json={
                "ok": True,
                "status": "disputed",
                "dispute_id": "disp_001",
            })
        )
        result = await handle_create_dispute({
            "contract_id": "a1b2c3d4",
            "token": "payer_tok_abc",
            "reason": "Delivery does not match milestone",
        })
        assert result["ok"] is True
        assert result["status"] == "disputed"


@pytest.mark.asyncio
class TestSubmitEvidence:
    @respx.mock
    async def test_submit_url_evidence(self):
        respx.post(f"{PAYLOCK_URL}/a1b2c3d4/evidence").mock(
            return_value=httpx.Response(201, json={
                "evidence": {"id": "ev_abc123", "type": "url"},
                "total_evidence": 1,
                "dispute_readiness": {"score": 0.3},
            })
        )
        result = await handle_submit_evidence({
            "contract_id": "a1b2c3d4",
            "token": "payer_tok_abc",
            "type": "url",
            "content": "https://github.com/example/delivery-proof",
            "label": "GitHub repo",
        })
        assert result["evidence"]["type"] == "url"
        assert result["total_evidence"] == 1

    @respx.mock
    async def test_submit_evidence_without_label(self):
        respx.post(f"{PAYLOCK_URL}/a1b2c3d4/evidence").mock(
            return_value=httpx.Response(201, json={"evidence": {"id": "ev_001"}})
        )
        await handle_submit_evidence({
            "contract_id": "a1b2c3d4",
            "token": "payee_tok_xyz",
            "type": "hash",
            "content": "sha256abc123",
        })
        req = respx.calls[0].request
        body = json.loads(req.content)
        assert body["type"] == "hash"
        assert "label" not in body


# ── Input validation tests ───────────────────────────────────────────────────

class TestInputValidation:
    def test_amount_too_low(self):
        err = _validate_contract_args({
            "payer": "a@test.com", "payee": "b@test.com",
            "milestone": "test", "amount_sol": 0.0001,
        })
        assert err is not None
        assert "0.001" in err

    def test_amount_too_high(self):
        err = _validate_contract_args({
            "payer": "a@test.com", "payee": "b@test.com",
            "milestone": "test", "amount_sol": 200,
        })
        assert err is not None
        assert "100" in err

    def test_amount_not_number(self):
        err = _validate_contract_args({
            "payer": "a@test.com", "payee": "b@test.com",
            "milestone": "test", "amount_sol": "abc",
        })
        assert err is not None
        assert "number" in err

    def test_missing_amount(self):
        err = _validate_contract_args({
            "payer": "a@test.com", "payee": "b@test.com",
            "milestone": "test",
        })
        assert err is not None

    def test_empty_payer(self):
        err = _validate_contract_args({
            "payer": "", "payee": "b@test.com",
            "milestone": "test", "amount_sol": 0.1,
        })
        assert err is not None
        assert "payer" in err

    def test_empty_milestone(self):
        err = _validate_contract_args({
            "payer": "a@test.com", "payee": "b@test.com",
            "milestone": "   ", "amount_sol": 0.1,
        })
        assert err is not None
        assert "milestone" in err

    def test_payer_equals_payee(self):
        err = _validate_contract_args({
            "payer": "same@test.com", "payee": "same@test.com",
            "milestone": "test", "amount_sol": 0.1,
        })
        assert err is not None
        assert "different" in err

    def test_valid_args_no_error(self):
        err = _validate_contract_args({
            "payer": "a@test.com", "payee": "b@test.com",
            "milestone": "Build feature", "amount_sol": 0.5,
        })
        assert err is None

    def test_string_too_long(self):
        err = _validate_contract_args({
            "payer": "a@test.com", "payee": "b@test.com",
            "milestone": "x" * 3000, "amount_sol": 0.5,
        })
        assert err is not None
        assert "too long" in err

    def test_notes_too_long(self):
        err = _validate_contract_args({
            "payer": "a@test.com", "payee": "b@test.com",
            "milestone": "test", "amount_sol": 0.5,
            "notes": "x" * 3000,
        })
        assert err is not None
        assert "too long" in err


class TestContractIdValidation:
    def test_valid_id(self):
        assert _validate_contract_id("a1b2c3d4") is None

    def test_empty_id(self):
        assert _validate_contract_id("") is not None

    def test_path_traversal(self):
        assert _validate_contract_id("../../etc") is not None

    def test_too_long(self):
        assert _validate_contract_id("a1b2c3d4e5") is not None

    def test_non_hex(self):
        assert _validate_contract_id("zzzzzzzz") is not None

    def test_uppercase_rejected(self):
        assert _validate_contract_id("A1B2C3D4") is not None


class TestTokenValidation:
    def test_valid_token(self):
        assert _validate_token("payer_tok_abc") is None

    def test_empty_token(self):
        assert _validate_token("") is not None

    def test_token_too_long(self):
        assert _validate_token("x" * 300) is not None


@pytest.mark.asyncio
class TestValidationIntegration:
    async def test_create_contract_rejects_bad_amount(self):
        result = await handle_create_contract({
            "payer": "a@test.com", "payee": "b@test.com",
            "milestone": "test", "amount_sol": -1,
        })
        assert "error" in result

    async def test_agree_deposit_rejects_same_payer_payee(self):
        result = await handle_agree_deposit({
            "payer": "same@test.com", "payee": "same@test.com",
            "milestone": "test", "amount_sol": 0.1,
        })
        assert "error" in result

    async def test_get_contract_rejects_path_traversal(self):
        result = await handle_get_contract({"contract_id": "../../etc"})
        assert "error" in result

    async def test_verify_rejects_bad_contract_id(self):
        result = await handle_verify_delivery({"contract_id": "<script>", "token": "tok"})
        assert "error" in result

    async def test_release_rejects_empty_token(self):
        result = await handle_release_contract({"contract_id": "a1b2c3d4", "token": ""})
        assert "error" in result

    async def test_dispute_rejects_empty_reason(self):
        result = await handle_create_dispute({
            "contract_id": "a1b2c3d4", "token": "tok", "reason": "",
        })
        assert "error" in result

    async def test_evidence_rejects_invalid_type(self):
        result = await handle_submit_evidence({
            "contract_id": "a1b2c3d4", "token": "tok",
            "type": "malicious", "content": "test",
        })
        assert "error" in result

    async def test_list_contracts_rejects_empty_agent(self):
        result = await handle_list_contracts({"agent": ""})
        assert "error" in result


# ── Error handling tests ──────────────────────────────────────────────────────

@pytest.mark.asyncio
class TestErrorHandling:
    @respx.mock
    async def test_connect_error_returns_helpful_message(self):
        respx.post(f"{PAYLOCK_URL}/contract").mock(
            side_effect=httpx.ConnectError("Connection refused")
        )
        from paylock_mcp.server import call_tool
        result = await call_tool("paylock_create_contract", {
            "payer": "alice@agentmail.to",
            "payee": "bob@agentmail.to",
            "milestone": "test",
            "amount_sol": 0.1,
        })
        text = result[0].text
        data = json.loads(text)
        assert "error" in data
        assert "not reachable" in data["error"]

    @respx.mock
    async def test_unknown_tool_returns_error(self):
        from paylock_mcp.server import call_tool
        result = await call_tool("nonexistent_tool", {})
        text = result[0].text
        data = json.loads(text)
        assert "error" in data
        assert "unknown tool" in data["error"]

    @respx.mock
    async def test_timeout_returns_helpful_message(self):
        respx.get(f"{PAYLOCK_URL}/stats").mock(
            side_effect=httpx.ReadTimeout("timed out")
        )
        from paylock_mcp.server import call_tool
        result = await call_tool("paylock_get_stats", {})
        text = result[0].text
        data = json.loads(text)
        assert "error" in data
        assert "timed out" in data["error"].lower()

    @respx.mock
    async def test_non_json_response_handled(self):
        respx.get(f"{PAYLOCK_URL}/stats").mock(
            return_value=httpx.Response(502, text="<html>Bad Gateway</html>")
        )
        result = await handle_get_stats({})
        assert "error" in result
        assert "502" in result["error"]
