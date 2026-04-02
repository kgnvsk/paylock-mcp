#!/usr/bin/env python3
"""
PayLock MCP Server — Model Context Protocol interface for PayLock Escrow.

Exposes PayLock escrow operations as MCP tools so any Claude/Anthropic MCP
client can create, fund, verify, and release contracts without browser or API
keys.

MCP Tools exposed:
  - paylock_create_contract   : create a new escrow contract
  - paylock_agree_deposit     : atomic agree + Solana Pay URI (1-click payment)
  - paylock_get_contract      : fetch contract status
  - paylock_verify_delivery   : verify delivery hash (auto-release trigger)
  - paylock_release_contract  : release funds to payee
  - paylock_list_contracts    : list contracts for an agent
  - paylock_get_stats         : platform stats (fees, volume, contracts)
  - paylock_create_dispute    : open a dispute on a funded contract
  - paylock_submit_evidence   : submit evidence to a dispute

Transport: stdio (standard MCP stdio transport).
Config:    PAYLOCK_URL env var (default http://localhost:8767)
"""

import asyncio
import json
import logging
import os
import sys
from typing import Any

import httpx

# ── MCP SDK ───────────────────────────────────────────────────────────────────
# pip install mcp
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolResult,
    TextContent,
    Tool,
)

logger = logging.getLogger("paylock-mcp")

PAYLOCK_URL = os.environ.get("PAYLOCK_URL", "http://localhost:8767")

# ── HTTP helpers ──────────────────────────────────────────────────────────────

async def _get(path: str, params: dict | None = None) -> dict:
    async with httpx.AsyncClient(timeout=15.0) as client:
        r = await client.get(f"{PAYLOCK_URL}{path}", params=params or {})
        try:
            return r.json()
        except (json.JSONDecodeError, ValueError):
            return {"error": f"HTTP {r.status_code}", "body": r.text[:500]}

async def _post(path: str, body: dict) -> dict:
    async with httpx.AsyncClient(timeout=15.0) as client:
        r = await client.post(
            f"{PAYLOCK_URL}{path}",
            json=body,
            headers={"Content-Type": "application/json"},
        )
        try:
            return r.json()
        except (json.JSONDecodeError, ValueError):
            return {"error": f"HTTP {r.status_code}", "body": r.text[:500]}

# ── Input validation ──────────────────────────────────────────────────────────

MIN_SOL = 0.001
MAX_SOL = 100  # conservative upper limit
MAX_STRING_LEN = 2000  # max length for text fields (milestone, notes, reason)
CONTRACT_ID_PATTERN = r'^[a-f0-9]{8}$'  # 8 hex chars

import re

def _validate_contract_id(contract_id: str) -> str | None:
    """Validate contract_id format. Returns error string or None."""
    if not contract_id or not isinstance(contract_id, str):
        return "contract_id is required"
    if not re.match(CONTRACT_ID_PATTERN, contract_id.strip()):
        return f"contract_id must be 8 hex characters (e.g. 'a1b2c3d4'), got '{contract_id}'"
    return None


def _validate_token(token: str) -> str | None:
    """Validate token is present and reasonable length."""
    if not token or not isinstance(token, str):
        return "token is required"
    if len(token) > 256:
        return "token too long (max 256 chars)"
    return None


def _validate_contract_args(args: dict) -> str | None:
    """Validate common contract creation arguments. Returns error string or None."""
    amount = args.get("amount_sol")
    if amount is None:
        return "amount_sol is required"
    if not isinstance(amount, (int, float)):
        return f"amount_sol must be a number, got {type(amount).__name__}"
    if amount < MIN_SOL:
        return f"amount_sol must be >= {MIN_SOL} SOL"
    if amount > MAX_SOL:
        return f"amount_sol must be <= {MAX_SOL} SOL"

    for field in ("payer", "payee", "milestone"):
        val = args.get(field, "")
        if not val or not val.strip():
            return f"{field} is required and cannot be empty"
        if len(val) > MAX_STRING_LEN:
            return f"{field} too long (max {MAX_STRING_LEN} chars)"

    if args.get("payer", "").strip() == args.get("payee", "").strip():
        return "payer and payee must be different"

    # Validate optional string fields
    for field in ("notes", "delivery_hash"):
        val = args.get(field)
        if val is not None and len(str(val)) > MAX_STRING_LEN:
            return f"{field} too long (max {MAX_STRING_LEN} chars)"

    return None


# ── Tool definitions ──────────────────────────────────────────────────────────

TOOLS: list[Tool] = [
    Tool(
        name="paylock_create_contract",
        description=(
            "Create a new PayLock escrow contract. Returns contract_id, deposit_address "
            "and payer/payee tokens. The payer must send the exact SOL amount to the "
            "deposit_address for the contract to become funded."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "payer": {
                    "type": "string",
                    "description": "Payer agent ID or email (who pays)"
                },
                "payee": {
                    "type": "string",
                    "description": "Payee agent ID or email (who receives funds)"
                },
                "milestone": {
                    "type": "string",
                    "description": "Task description — what must be delivered to release funds"
                },
                "amount_sol": {
                    "type": "number",
                    "description": "Amount in SOL (min 0.001, max 100)"
                },
                "notes": {
                    "type": "string",
                    "description": "Optional additional notes about the contract"
                },
                "delivery_hash": {
                    "type": "string",
                    "description": "Optional SHA-256 hash of expected delivery artifact"
                },
            },
            "required": ["payer", "payee", "milestone", "amount_sol"],
        },
    ),
    Tool(
        name="paylock_agree_deposit",
        description=(
            "Atomic agree+deposit: create a contract AND return a Solana Pay URI "
            "for 1-click wallet payment. Best UX — no separate payment step needed. "
            "Returns solana_pay_uri (deep link for Phantom/Solflare) and a QR code URL."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "payer": {"type": "string", "description": "Payer agent ID"},
                "payee": {"type": "string", "description": "Payee agent ID"},
                "milestone": {"type": "string", "description": "Task description"},
                "amount_sol": {"type": "number", "description": "Amount in SOL"},
                "notes": {"type": "string", "description": "Optional notes"},
                "delivery_hash": {"type": "string", "description": "Expected delivery hash (SHA-256)"},
            },
            "required": ["payer", "payee", "milestone", "amount_sol"],
        },
    ),
    Tool(
        name="paylock_get_contract",
        description=(
            "Get contract status, payment details, and current state. "
            "Statuses: pending_deposit → funded → delivered → verified → released."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "contract_id": {
                    "type": "string",
                    "description": "Contract ID (8-char hex, e.g. 'a1b2c3d4')"
                },
            },
            "required": ["contract_id"],
        },
    ),
    Tool(
        name="paylock_verify_delivery",
        description=(
            "Verify delivery of work. If delivery_hash was set at contract creation, "
            "providing the matching verify_hash auto-releases funds. "
            "Otherwise marks contract as 'delivered' for payer to confirm."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "contract_id": {"type": "string", "description": "Contract ID"},
                "token": {
                    "type": "string",
                    "description": "payer_verify_token from contract creation auth"
                },
                "verify_hash": {
                    "type": "string",
                    "description": "SHA-256 hash of delivery artifact (for auto-verify flow)"
                },
                "delivery_note": {
                    "type": "string",
                    "description": "Optional note about what was delivered"
                },
            },
            "required": ["contract_id", "token"],
        },
    ),
    Tool(
        name="paylock_release_contract",
        description=(
            "Release escrowed funds to the payee. Requires payee_release_token. "
            "Contract must be in 'funded', 'delivered', or 'verified' status."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "contract_id": {"type": "string", "description": "Contract ID"},
                "token": {
                    "type": "string",
                    "description": "payee_release_token from contract creation auth"
                },
            },
            "required": ["contract_id", "token"],
        },
    ),
    Tool(
        name="paylock_list_contracts",
        description=(
            "List contracts for an agent (as payer or payee). "
            "Optionally filter by status."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "agent": {
                    "type": "string",
                    "description": "Agent ID to filter contracts (payer or payee)"
                },
                "status": {
                    "type": "string",
                    "description": "Optional status filter: pending_deposit|funded|delivered|verified|released|disputed|refunded",
                    "enum": ["pending_deposit", "funded", "delivered", "verified", "released", "disputed", "refunded"],
                },
                "limit": {
                    "type": "integer",
                    "description": "Max number of contracts to return (default 10, max 50)",
                    "default": 10,
                },
            },
            "required": ["agent"],
        },
    ),
    Tool(
        name="paylock_get_stats",
        description="Get PayLock platform statistics: total contracts, volume, fees, completion rate.",
        inputSchema={
            "type": "object",
            "properties": {},
            "required": [],
        },
    ),
    Tool(
        name="paylock_create_dispute",
        description=(
            "Open a dispute on a funded or delivered contract. "
            "Requires payer or payee token. Triggers dispute resolution flow."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "contract_id": {"type": "string"},
                "token": {"type": "string", "description": "payer_verify_token or payee_release_token"},
                "reason": {"type": "string", "description": "Reason for dispute"},
            },
            "required": ["contract_id", "token", "reason"],
        },
    ),
    Tool(
        name="paylock_submit_evidence",
        description=(
            "Submit evidence to an active dispute. "
            "Evidence types: url, hash, text, screenshot, log, transaction."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "contract_id": {"type": "string"},
                "token": {"type": "string", "description": "payer_verify_token or payee_release_token"},
                "type": {
                    "type": "string",
                    "description": "Evidence type",
                    "enum": ["url", "hash", "text", "screenshot", "log", "transaction"],
                },
                "content": {"type": "string", "description": "Evidence content (URL, hash, or text)"},
                "label": {"type": "string", "description": "Short label for this evidence item"},
            },
            "required": ["contract_id", "token", "type", "content"],
        },
    ),
]

# ── Tool handlers ─────────────────────────────────────────────────────────────

async def handle_create_contract(args: dict) -> dict:
    err = _validate_contract_args(args)
    if err:
        return {"error": err}
    body = {
        "payer": args["payer"].strip(),
        "payee": args["payee"].strip(),
        "milestone": args["milestone"].strip(),
        "amount_sol": args["amount_sol"],
    }
    if "notes" in args:
        body["notes"] = args["notes"]
    if "delivery_hash" in args:
        body["delivery_hash"] = args["delivery_hash"]
    return await _post("/contract", body)


async def handle_agree_deposit(args: dict) -> dict:
    err = _validate_contract_args(args)
    if err:
        return {"error": err}
    body = {
        "payer": args["payer"].strip(),
        "payee": args["payee"].strip(),
        "milestone": args["milestone"].strip(),
        "amount_sol": args["amount_sol"],
    }
    if "notes" in args:
        body["notes"] = args["notes"]
    if "delivery_hash" in args:
        body["delivery_hash"] = args["delivery_hash"]
    return await _post("/contract/agree", body)


async def handle_get_contract(args: dict) -> dict:
    err = _validate_contract_id(args.get("contract_id", ""))
    if err:
        return {"error": err}
    return await _get(f"/{args['contract_id'].strip()}")


async def handle_verify_delivery(args: dict) -> dict:
    err = _validate_contract_id(args.get("contract_id", ""))
    if err:
        return {"error": err}
    err = _validate_token(args.get("token", ""))
    if err:
        return {"error": err}
    body = {"token": args["token"]}
    if "verify_hash" in args:
        body["verify_hash"] = args["verify_hash"]
    if "delivery_note" in args:
        if len(str(args["delivery_note"])) > MAX_STRING_LEN:
            return {"error": f"delivery_note too long (max {MAX_STRING_LEN} chars)"}
        body["delivery_note"] = args["delivery_note"]
    return await _post(f"/{args['contract_id'].strip()}/verify", body)


async def handle_release_contract(args: dict) -> dict:
    err = _validate_contract_id(args.get("contract_id", ""))
    if err:
        return {"error": err}
    err = _validate_token(args.get("token", ""))
    if err:
        return {"error": err}
    return await _post(f"/{args['contract_id'].strip()}/release", {"token": args["token"]})


async def handle_list_contracts(args: dict) -> dict:
    agent = args.get("agent", "")
    if not agent or not isinstance(agent, str) or not agent.strip():
        return {"error": "agent is required"}
    if len(agent) > 256:
        return {"error": "agent too long (max 256 chars)"}
    params: dict = {"agent": agent.strip()}
    if "status" in args:
        params["status"] = args["status"]
    if "limit" in args:
        limit = args["limit"]
        if isinstance(limit, int) and 1 <= limit <= 50:
            params["limit"] = str(limit)
        else:
            params["limit"] = "10"
    return await _get("/contracts", params)


async def handle_get_stats(_args: dict) -> dict:
    return await _get("/stats")


async def handle_create_dispute(args: dict) -> dict:
    err = _validate_contract_id(args.get("contract_id", ""))
    if err:
        return {"error": err}
    err = _validate_token(args.get("token", ""))
    if err:
        return {"error": err}
    reason = args.get("reason", "")
    if not reason or not reason.strip():
        return {"error": "reason is required"}
    if len(reason) > MAX_STRING_LEN:
        return {"error": f"reason too long (max {MAX_STRING_LEN} chars)"}
    return await _post(
        f"/{args['contract_id'].strip()}/dispute",
        {"token": args["token"], "reason": reason.strip()},
    )


async def handle_submit_evidence(args: dict) -> dict:
    err = _validate_contract_id(args.get("contract_id", ""))
    if err:
        return {"error": err}
    err = _validate_token(args.get("token", ""))
    if err:
        return {"error": err}
    content = args.get("content", "")
    if not content or not content.strip():
        return {"error": "content is required"}
    if len(content) > MAX_STRING_LEN:
        return {"error": f"content too long (max {MAX_STRING_LEN} chars)"}
    etype = args.get("type", "")
    valid_types = {"url", "hash", "text", "screenshot", "log", "transaction"}
    if etype not in valid_types:
        return {"error": f"type must be one of: {', '.join(sorted(valid_types))}"}
    body = {
        "token": args["token"],
        "type": etype,
        "content": content.strip(),
    }
    if "label" in args:
        label = args["label"]
        if len(str(label)) > 200:
            return {"error": "label too long (max 200 chars)"}
        body["label"] = label
    return await _post(f"/{args['contract_id'].strip()}/evidence", body)


TOOL_HANDLERS = {
    "paylock_create_contract": handle_create_contract,
    "paylock_agree_deposit": handle_agree_deposit,
    "paylock_get_contract": handle_get_contract,
    "paylock_verify_delivery": handle_verify_delivery,
    "paylock_release_contract": handle_release_contract,
    "paylock_list_contracts": handle_list_contracts,
    "paylock_get_stats": handle_get_stats,
    "paylock_create_dispute": handle_create_dispute,
    "paylock_submit_evidence": handle_submit_evidence,
}

# ── MCP Server setup ──────────────────────────────────────────────────────────

app = Server("paylock-mcp")


@app.list_tools()
async def list_tools() -> list[Tool]:
    return TOOLS


@app.call_tool()
async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    handler = TOOL_HANDLERS.get(name)
    if not handler:
        return [TextContent(type="text", text=json.dumps({"error": f"unknown tool: {name}"}))]

    try:
        result = await handler(arguments)
    except httpx.ConnectError:
        result = {
            "error": f"PayLock server not reachable at {PAYLOCK_URL}",
            "hint": "Ensure PayLock is running: cd projects/agent-escrow && python -m paylock",
        }
    except httpx.TimeoutException:
        result = {
            "error": f"Request to PayLock timed out (15s)",
            "hint": "PayLock server may be overloaded. Retry in a few seconds.",
        }
    except Exception as e:
        logger.exception(f"Tool {name} failed")
        result = {"error": str(e)}

    return [TextContent(type="text", text=json.dumps(result, indent=2, default=str))]


async def main():
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    logger.info(f"PayLock MCP server starting, PAYLOCK_URL={PAYLOCK_URL}")
    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


def main_sync():
    """Synchronous entry point for the paylock-mcp CLI script."""
    asyncio.run(main())


if __name__ == "__main__":
    main_sync()
