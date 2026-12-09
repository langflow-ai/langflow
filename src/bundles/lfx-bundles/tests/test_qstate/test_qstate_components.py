"""Unit tests for the qstate components with mocked HTTP calls.

Requests are intercepted at ``httpx.Client.request``, so the tests exercise the
real endpoint selection, payloads and error handling of the client.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.qstate.qstate_common import (
    API_BASE_URL,
    USER_AGENT,
    canonical_json,
    format_amount,
    record_sha256,
)
from lfx_bundles.qstate.qstate_swap_quote import QstateSwapQuoteComponent, summarize_quote
from lfx_bundles.qstate.qstate_swap_receipt import QstateSwapReceiptComponent
from lfx_bundles.qstate.qstate_verify_receipt import QstateVerifyReceiptComponent

USDC_BASE = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
TAKER = "0x000000000000000000000000000000000000dEaD"
TX_HASH = "0x" + "ab" * 32
COW_ORDER = "0x" + "cd" * 56
SOLANA_SIGNATURE = "5" * 87
SOLANA_WALLET = "SolanaRecipient" + "1" * 29

QUOTE = {
    "quote_id": "qs_test123",
    "chain": "base",
    "source": "kyberswap",
    "source_name": "KyberSwap Aggregator API v1",
    "sell": {"token": "native", "amount": "10000000000000000", "symbol": "ETH", "decimals": 18},
    "buy": {"token": USDC_BASE.lower(), "amount": "14628212", "symbol": "USDC", "decimals": 6},
    "fee": {
        "bps": 85,
        "percent": "0.85%",
        "recipient": "0x5f2dAbA9EA8B95d86195412A24F3Ab0168791696",
        "amount": "85000000000000",
    },
    "transaction": {"to": "0x6131B5fae19EA4f9D964eAc0408E4408b66337b5", "data": "0x", "value": "10000000000000000"},
}
RECEIPT = {
    "receipt_format": "qstate-notary/v1",
    "type": "single",
    "hash": "ab" * 32,
    "message": "qstate-notary/v1\ntype=single",
    "signature": "AQGnDQ==",
}
SWAP_RECORD = {
    "type": "qstate-swap-executed/v1",
    "chain": "base",
    "chain_id": 8453,
    "block": 7,
    "approved": None,
    "release_match": False,
    "fee_transfers": [{"to": "0x5f2d", "amount": "85"}],
    "note": "Zürich ✓",
    "Z": 1,
    "ratio": 2.0,
}
# The qstate service's canonicalJson(SWAP_RECORD), produced by its JavaScript implementation.
SWAP_RECORD_CANONICAL = (
    '{"Z":1,"approved":null,"block":7,"chain":"base","chain_id":8453,'
    '"fee_transfers":[{"amount":"85","to":"0x5f2d"}],"note":"Zürich ✓","ratio":2,'
    '"release_match":false,"type":"qstate-swap-executed/v1"}'
)


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("POST", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _quote(**values) -> QstateSwapQuoteComponent:
    component = QstateSwapQuoteComponent()
    component.set(
        **{
            "chain": "base",
            "sell_token": "native",
            "buy_token": USDC_BASE,
            "sell_amount": "10000000000000000",
            "taker": TAKER,
            **values,
        }
    )
    return component


def _receipt(**values) -> QstateSwapReceiptComponent:
    component = QstateSwapReceiptComponent()
    component.set(**{"chain": "base", "tx_hash": TX_HASH, **values})
    return component


def _verify(**values) -> QstateVerifyReceiptComponent:
    component = QstateVerifyReceiptComponent()
    component.set(**{"receipt": json.dumps(RECEIPT), **values})
    return component


ALL_COMPONENTS = [QstateSwapQuoteComponent, QstateSwapReceiptComponent, QstateVerifyReceiptComponent]


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_input_names_do_not_shadow_component_attributes(component_class: type[Component]) -> None:
    shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
    assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_metadata_and_no_credentials(component_class: type[Component]) -> None:
    component = component_class()
    assert component.icon == "Qstate"
    assert "qstate.tensorust.com" in component.documentation
    # Every component is free and keyless: no secret inputs at all.
    assert not [inp.name for inp in component_class.inputs if type(inp).__name__ == "SecretStrInput"]


@pytest.mark.unit
class TestQstateSwapQuote:
    def test_quote_posts_the_route_and_returns_the_fee(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=QUOTE)) as request:
            quote = _quote().get_quote()

        method, url = request.call_args.args
        assert method == "POST"
        assert url == f"{API_BASE_URL}/api/swap/quote"
        assert request.call_args.kwargs["params"] is None
        assert request.call_args.kwargs["headers"]["User-Agent"] == USER_AGENT
        assert request.call_args.kwargs["json"] == {
            "chain": "base",
            "sell_token": "native",
            "buy_token": USDC_BASE,
            "sell_amount": "10000000000000000",
            "taker": TAKER,
            "slippage_bps": 50,
        }
        assert quote.data["fee"]["percent"] == "0.85%"
        assert quote.data["transaction"] == QUOTE["transaction"]
        assert quote.text.startswith("0.01 ETH -> 14.628212 USDC via KyberSwap Aggregator API v1.")
        assert "Fee 0.85% (85000000000000 base units)" in quote.text
        assert "Unsigned transaction included" in quote.text

    def test_optional_inputs_are_sent(self) -> None:
        component = _quote(
            dest_chain="solana",
            recipient=SOLANA_WALLET,
            slippage_bps=5000,
            swap_source="relay",
            partner=" ShKeeper ",
        )
        with patch("httpx.Client.request", return_value=_response(json_body=QUOTE)) as request:
            component.get_quote()

        sent = request.call_args.kwargs["json"]
        assert sent["dest_chain"] == "solana"
        assert sent["recipient"] == SOLANA_WALLET
        assert sent["slippage_bps"] == 1000
        assert sent["source"] == "relay"
        assert sent["partner"] == "shkeeper"

    def test_price_only_sends_dry(self) -> None:
        dry = {**QUOTE, "quote_id": None, "dry": True, "transaction": None}
        with patch("httpx.Client.request", return_value=_response(json_body=dry)) as request:
            quote = _quote(price_only=True).get_quote()

        assert request.call_args.kwargs["params"] == {"dry": "1"}
        assert quote.text.endswith("Price only: no transaction.")

    @pytest.mark.parametrize(
        ("change", "message"),
        [
            ({"chain": "tron"}, "Choose the chain"),
            ({"sell_token": "ETH; DROP"}, "sell token"),
            ({"buy_token": ""}, "buy token"),
            ({"sell_amount": "1.5"}, "whole number of base units"),
            ({"sell_amount": "0"}, "whole number of base units"),
            ({"taker": "me"}, "taker wallet"),
            ({"dest_chain": "mars"}, "destination chain"),
            ({"swap_source": "uniswap"}, "Choose the source"),
            ({"partner": "not a partner!"}, "partner id"),
        ],
    )
    def test_bad_inputs_make_no_request(self, change: dict[str, str], message: str) -> None:
        with patch("httpx.Client.request") as request:
            quote = _quote(**change).get_quote()

        request.assert_not_called()
        assert message in quote.data["error"]

    def test_api_error_is_returned(self) -> None:
        body = {"error": "sell_token must be a 0x token address on Base"}
        with patch("httpx.Client.request", return_value=_response(400, json_body=body)):
            quote = _quote().get_quote()

        assert quote.data["error"] == "qstate API error (400): sell_token must be a 0x token address on Base"

    def test_sanctioned_address_is_explained(self) -> None:
        with patch("httpx.Client.request", return_value=_response(451, json_body={"error": "taker is listed"})):
            quote = _quote().get_quote()

        assert "OFAC SDN list (451)" in quote.data["error"]

    def test_rate_limit_is_explained(self) -> None:
        with patch("httpx.Client.request", return_value=_response(429, text="slow down")):
            quote = _quote().get_quote()

        assert quote.data["error"] == "qstate rate limit exceeded (429); try again shortly: slow down"

    def test_non_json_response_is_an_error(self) -> None:
        with patch("httpx.Client.request", return_value=_response(text="<html>bad gateway</html>")):
            quote = _quote().get_quote()

        assert "not JSON" in quote.data["error"]

    def test_timeout_is_an_error(self) -> None:
        with patch("httpx.Client.request", side_effect=httpx.ReadTimeout("slow")):
            quote = _quote(timeout=2.5).get_quote()

        assert quote.data["error"] == "qstate request timed out after 2.5 seconds."

    def test_unreachable_api_is_an_error(self) -> None:
        with patch("httpx.Client.request", side_effect=httpx.ConnectError("connection refused")):
            quote = _quote().get_quote()

        assert quote.data["error"].startswith("Could not reach the qstate API: ConnectError")


@pytest.mark.unit
class TestAmounts:
    def test_long_amounts_keep_every_digit(self) -> None:
        amount = "1" * 78
        assert format_amount({"amount": amount, "decimals": 18, "symbol": "X"}) == f"{amount[:60]}.{amount[60:]} X"
        long_amount = {"amount": "123456789012345678901234567890", "decimals": 18, "symbol": "X"}
        assert format_amount(long_amount) == "123456789012.34567890123456789 X"

    def test_whole_amounts_have_no_exponent(self) -> None:
        assert format_amount({"amount": "100", "decimals": 0, "symbol": "T"}) == "100 T"

    def test_amount_without_decimals_is_labelled_base_units(self) -> None:
        body = {"sell": {"amount": "123", "symbol": "USDC"}, "buy": {"amount": "5", "token": "0xabc"}}
        assert summarize_quote(body).startswith("123 base units of USDC -> 5 base units of 0xabc via qstate.")


@pytest.mark.unit
class TestQstateSwapReceipt:
    def test_evm_transaction_is_sent_as_tx_hash(self) -> None:
        body = {"record": {"chain": "base", "tx_hash": TX_HASH}, "receipt": RECEIPT}
        with patch("httpx.Client.request", return_value=_response(json_body=body)) as request:
            receipt = _receipt(tx_hash=TX_HASH.upper().replace("0X", ""), quote_id="qs_test123").get_receipt()

        assert request.call_args.args[1] == f"{API_BASE_URL}/api/swap/receipt"
        assert request.call_args.kwargs["json"] == {"chain": "base", "tx_hash": TX_HASH, "quote_id": "qs_test123"}
        assert receipt.data["receipt"] == RECEIPT
        assert receipt.text == f"Post-quantum receipt issued for {TX_HASH} on base."

    def test_cow_order_is_sent_as_order_uid(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"record": {}})) as request:
            _receipt(tx_hash=COW_ORDER).get_receipt()

        assert request.call_args.kwargs["json"] == {"chain": "base", "order_uid": COW_ORDER}

    def test_solana_signature_is_sent_as_signature(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"record": {}})) as request:
            _receipt(chain="solana", tx_hash=SOLANA_SIGNATURE).get_receipt()

        assert request.call_args.kwargs["json"] == {"chain": "solana", "signature": SOLANA_SIGNATURE}

    def test_already_issued_receipt_is_returned(self) -> None:
        body = {"record": {"chain": "base", "tx_hash": TX_HASH}, "receipt": RECEIPT, "already_issued": True}
        with patch("httpx.Client.request", return_value=_response(json_body=body)):
            receipt = _receipt().get_receipt()

        assert receipt.text.startswith("A receipt was already issued")

    @pytest.mark.parametrize(
        "change",
        [
            {"chain": "bitcoin"},
            {"tx_hash": "0x1234"},
            {"tx_hash": ""},
            {"chain": "solana", "tx_hash": "0OIl" * 20},
            {"quote_id": "bad id!"},
        ],
    )
    def test_bad_inputs_make_no_request(self, change: dict[str, str]) -> None:
        with patch("httpx.Client.request") as request:
            receipt = _receipt(**change).get_receipt()

        request.assert_not_called()
        assert "error" in receipt.data

    def test_missing_transaction_is_returned(self) -> None:
        body = {"error": f"transaction {TX_HASH} not found on Base (yet)"}
        with patch("httpx.Client.request", return_value=_response(404, json_body=body)):
            receipt = _receipt().get_receipt()

        assert receipt.data["error"] == f"qstate API error (404): transaction {TX_HASH} not found on Base (yet)"


@pytest.mark.unit
class TestQstateVerifyReceipt:
    def test_valid_receipt(self) -> None:
        body = {"valid": True, "signature": {"ml_dsa": True, "slh_dsa": True}, "fields_match": True}
        with patch("httpx.Client.request", return_value=_response(json_body=body)) as request:
            result = _verify().verify_receipt()

        assert request.call_args.args[1] == f"{API_BASE_URL}/api/verify"
        assert request.call_args.kwargs["json"] == {"receipt": RECEIPT}
        assert result.data["valid"] is True
        assert result.text.startswith("Valid:")

    def test_swap_receipt_answer_is_unwrapped_and_item_is_sent(self) -> None:
        wrapped = {"record": {"chain": "base"}, "record_sha256": "00", "receipt": RECEIPT}
        item = {"hash": "aa", "index": 0, "audit_path": []}
        with patch("httpx.Client.request", return_value=_response(json_body={"valid": True})) as request:
            _verify(receipt=json.dumps(wrapped), batch_item=json.dumps(item)).verify_receipt()

        assert request.call_args.kwargs["json"] == {"receipt": RECEIPT, "item": item}

    def test_invalid_receipt_is_a_result_not_an_error(self) -> None:
        body = {"valid": False, "signature": {"ml_dsa": False, "slh_dsa": False}, "error": "signature mismatch"}
        with patch("httpx.Client.request", return_value=_response(400, json_body=body)):
            result = _verify().verify_receipt()

        assert result.data["valid"] is False
        assert "error" in result.data
        assert result.text == "Not valid: signature mismatch."

    @pytest.mark.parametrize(
        ("receipt", "message"),
        [("", "Enter the receipt"), ("{not json", "not valid JSON"), ("[1, 2]", "must be a JSON object")],
    )
    def test_bad_receipt_makes_no_request(self, receipt: str, message: str) -> None:
        with patch("httpx.Client.request") as request:
            result = _verify(receipt=receipt).verify_receipt()

        request.assert_not_called()
        assert message in result.data["error"]

    def test_oversized_receipt_makes_no_request(self) -> None:
        with patch("httpx.Client.request") as request:
            result = _verify(receipt="x" * 400_001).verify_receipt()

        request.assert_not_called()
        assert "too large" in result.data["error"]

    def test_server_error_without_verdict_is_an_error(self) -> None:
        with patch("httpx.Client.request", return_value=_response(500, json_body={"error": "boom"})):
            result = _verify().verify_receipt()

        assert result.data["error"] == "qstate API error (500): boom"

    def test_canonical_json_matches_the_service(self) -> None:
        assert canonical_json(SWAP_RECORD) == SWAP_RECORD_CANONICAL

    def test_swap_receipt_answer_with_its_signed_record_is_valid(self) -> None:
        receipt = {**RECEIPT, "hash": record_sha256(SWAP_RECORD)}
        answer = {"record": SWAP_RECORD, "receipt": receipt}
        with patch("httpx.Client.request", return_value=_response(json_body={"valid": True})) as request:
            result = _verify(receipt=json.dumps(answer)).verify_receipt()

        assert request.call_args.kwargs["json"] == {"receipt": receipt}
        assert result.data["valid"] is True
        assert result.data["record_matches_hash"] is True
        assert result.text.endswith("The swap record matches the signed hash.")

    def test_edited_swap_record_is_not_valid(self) -> None:
        receipt = {**RECEIPT, "hash": record_sha256(SWAP_RECORD)}
        answer = {"record": {**SWAP_RECORD, "chain_id": 1}, "receipt": receipt}
        with patch("httpx.Client.request", return_value=_response(json_body={"valid": True})):
            result = _verify(receipt=json.dumps(answer)).verify_receipt()

        assert result.data["valid"] is False
        assert result.data["record_matches_hash"] is False
        assert result.text == "Not valid: the swap record does not match the hash the receipt signs."

    @pytest.mark.parametrize(
        "answer",
        [
            {"record_sha256": "ab" * 32, "receipt": RECEIPT},
            {"record": None, "receipt": RECEIPT},
            {"record": "tx", "receipt": RECEIPT},
            {"record": [1, 2], "receipt": RECEIPT},
        ],
    )
    def test_swap_receipt_answer_without_an_object_record_makes_no_request(self, answer: dict[str, Any]) -> None:
        with patch("httpx.Client.request") as request:
            result = _verify(receipt=json.dumps(answer)).verify_receipt()

        request.assert_not_called()
        assert result.data["error"].startswith("A qstate Swap Receipt answer must include its swap record")

    def test_verify_request_shape_without_record_checks_signatures_only(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"valid": True})) as request:
            result = _verify(receipt=json.dumps({"receipt": RECEIPT})).verify_receipt()

        assert request.call_args.kwargs["json"] == {"receipt": RECEIPT}
        assert result.data["valid"] is True
        assert "record_matches_hash" not in result.data

    def test_numbers_serialize_like_javascript(self) -> None:
        numbers = [1e-7, 1e21, 1e16, 0.1, -2.5e-8, 2.0, 1e-6, 1.7976931348623157e308, 5e-324, -0.0, 2**60 + 1]
        # JSON.stringify output from the service's runtime (Node) for the same values.
        expected = (
            "[1e-7,1e+21,10000000000000000,0.1,-2.5e-8,2,0.000001,1.7976931348623157e+308,5e-324,0,1152921504606847000]"
        )
        assert canonical_json(numbers) == expected

    def test_keys_and_strings_serialize_like_javascript(self) -> None:
        # JSON.stringify sorts by UTF-16 code unit (the emoji's high surrogate sorts before U+FFFF)
        # and escapes a lone surrogate.
        value = {"\uffff": 1, "\U0001f600": 2, "b": "\ud800x", "a": "\u001f\u2028"}
        assert canonical_json(value) == '{"a":"\\u001f\u2028","b":"\\ud800x","\U0001f600":2,"\uffff":1}'
