"""Corners of acting on a payment that already exists.

A refund, a cancellation and a status query are built, rebuilt and read back
before anything is booked: a caller edits a prepared request, the client signs
a copy of it, and the gateway's answer is parsed into the same model the shop
wrote. Each of those steps has to keep the two rules a request carries -- it
names a payment, and an amount it mentions is an amount -- or an invalid
document would reach the gateway through a copy nobody checked. The tests here
drive those rules through ``dataclasses.replace``, through parsing, and through
the client, and pin down what a made-up message id is, what an empty element
counts as, and what still has to fail when verification is turned off.
"""

from __future__ import annotations

import dataclasses
import hashlib
from typing import Any

import pytest

from bluemedia import (
    CANCEL_FIELD_ORDER,
    REFUND_FIELD_ORDER,
    SUCCESS,
    TRANSACTION_STATUS_FIELD_ORDER,
    CancelRequest,
    CancelResponse,
    Client,
    GatewayError,
    GatewayStatusError,
    MissingElementError,
    MissingReferenceError,
    Notification,
    NotificationList,
    RefundAmountError,
    RefundRequest,
    RefundResponse,
    ResponseMismatchError,
    ResponseVerificationError,
    StatusRequest,
    UnexpectedRootError,
    new_message_id,
    string_to_sign,
)

KEY = "9dfc5eb3d1b2f4e0"
SERVICE_ID = "123456"
MESSAGE_ID = "M-1"

RECURRING_ITN = (
    "<transactionList><serviceID>123456</serviceID><transactions>"
    "<transaction>"
    "<orderID>5555</orderID><remoteID>AB-1</remoteID>"
    "<amount>10.99</amount><currency>PLN</currency>"
    "<paymentDate>20260818120000</paymentDate>"
    "<paymentStatus>SUCCESS</paymentStatus>"
    "<recurringData>"
    "<recurringAction>INIT</recurringAction>"
    "<clientHash>CLIENT-HASH</clientHash>"
    "</recurringData>"
    "</transaction></transactions></transactionList>"
)


class Response:
    def __init__(self, text: str, status_code: int = 200) -> None:
        self.text = text
        self.status_code = status_code


class Transport:
    """Answers with a canned response, or with one built from what was sent."""

    def __init__(self, response: Any) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    def post(self, url, *, content, headers, timeout):
        self.calls.append({"url": url, "content": content})
        if callable(self.response):
            return self.response(content.decode("utf-8"))
        return self.response


def refund_request(**overrides: Any) -> RefundRequest:
    message = RefundRequest(
        service_id=SERVICE_ID, message_id=MESSAGE_ID, remote_id="AB-1"
    )
    return dataclasses.replace(message, **overrides) if overrides else message


def refund_response(**overrides: Any) -> RefundResponse:
    message = RefundResponse(
        service_id=SERVICE_ID,
        message_id=MESSAGE_ID,
        remote_id="AB-1",
        remote_out_id="AB-1-R",
        amount="10.99",
        currency="PLN",
        refund_status=SUCCESS,
    )
    return dataclasses.replace(message, **overrides) if overrides else message


def refund_answer(key: str = KEY, **overrides: Any) -> str:
    return refund_response(**overrides).signed(key).to_xml()


def cancel_answer(key: str = KEY, **overrides: Any) -> str:
    message = CancelResponse(
        service_id=SERVICE_ID,
        message_id=MESSAGE_ID,
        remote_id="AB-1",
        order_id="5555",
        cancel_status=SUCCESS,
    )
    if overrides:
        message = dataclasses.replace(message, **overrides)
    return message.signed(key).to_xml()


def notification(**overrides: Any) -> Notification:
    message = Notification(
        service_id=SERVICE_ID,
        order_id="5555",
        remote_id="AB-1",
        amount="10.99",
        currency="PLN",
        payment_date="20260818120000",
        payment_status=SUCCESS,
    )
    return dataclasses.replace(message, **overrides) if overrides else message


def status_answer(*notifications: Notification) -> str:
    return NotificationList(
        service_id=SERVICE_ID, notifications=notifications
    ).to_xml()


def client(body: Any, **kwargs: Any) -> tuple[Client, Transport]:
    transport = Transport(Response(body) if isinstance(body, str) else body)
    return Client(SERVICE_ID, KEY, http=transport, **kwargs), transport


def sent(transport: Transport, model: type) -> Any:
    return model.from_xml(transport.calls[0]["content"].decode("utf-8"))


@pytest.mark.parametrize(
    "edit",
    [{"remote_id": None}, {"remote_id": ""}, {"remote_id": " \n"}],
    ids=["dropped", "emptied", "blanked"],
)
def test_an_edit_that_leaves_the_payment_unnamed_is_refused(edit):
    request = RefundRequest(
        service_id=SERVICE_ID, message_id=MESSAGE_ID, remote_id="AB-1"
    )
    with pytest.raises(MissingReferenceError):
        dataclasses.replace(request, **edit)


@pytest.mark.parametrize("amount", ["", "   ", "\t"])
def test_an_edit_that_blanks_the_amount_is_refused(amount):
    with pytest.raises(RefundAmountError):
        dataclasses.replace(refund_request(amount="5.00"), amount=amount)


def test_an_edit_may_drop_the_amount_and_make_the_refund_whole():
    partial = refund_request(amount="5.00", currency="PLN")
    whole = dataclasses.replace(partial, amount=None)
    assert whole.partial is False
    assert string_to_sign(whole.to_fields(), REFUND_FIELD_ORDER) == (
        "123456|M-1|AB-1|PLN"
    )


def test_the_payment_is_missed_before_the_amount_is_read():
    with pytest.raises(MissingReferenceError):
        RefundRequest(service_id=SERVICE_ID, message_id=MESSAGE_ID, amount="")


@pytest.mark.parametrize(
    "element",
    ["<amount/>", "<amount></amount>", "<amount>   </amount>"],
    ids=["self closing", "empty", "whitespace"],
)
def test_an_amount_element_holding_nothing_is_no_amount_at_all(element):
    document = (
        "<transactionRefundRequest><serviceID>123456</serviceID>"
        f"<messageID>M-1</messageID><remoteID>AB-1</remoteID>{element}"
        "</transactionRefundRequest>"
    )
    request = RefundRequest.from_xml(document)
    assert request.amount is None
    assert request.partial is False


def test_a_refund_written_in_another_element_order_signs_the_same():
    request = RefundRequest(
        service_id=SERVICE_ID,
        message_id=MESSAGE_ID,
        remote_id="AB-1",
        order_id="5555",
        amount="5.00",
        currency="PLN",
    )
    document = (
        "<transactionRefundRequest>"
        "<currency>PLN</currency><amount>5.00</amount>"
        "<orderID>5555</orderID><remoteID>AB-1</remoteID>"
        "<messageID>M-1</messageID><serviceID>123456</serviceID>"
        "</transactionRefundRequest>"
    )
    parsed = RefundRequest.from_xml(document)
    assert parsed == request
    assert parsed.sign(KEY) == request.sign(KEY)


def test_two_requests_signing_alike_are_still_two_documents():
    assert CANCEL_FIELD_ORDER == TRANSACTION_STATUS_FIELD_ORDER
    fields = {
        "service_id": SERVICE_ID,
        "message_id": MESSAGE_ID,
        "order_id": "5555",
    }
    cancel = CancelRequest(**fields)
    status = StatusRequest(**fields)
    assert cancel.sign(KEY) == status.sign(KEY)

    with pytest.raises(UnexpectedRootError) as excinfo:
        CancelRequest.from_xml(status.to_xml())
    assert excinfo.value.expected == "transactionCancelRequest"


def test_a_made_up_message_id_is_lower_case_hex():
    made_up = {new_message_id() for _ in range(64)}
    assert len(made_up) == 64
    assert all(len(value) == 32 for value in made_up)
    assert all(set(value) <= set("0123456789abcdef") for value in made_up)


@pytest.mark.parametrize(
    ("call", "model", "answer"),
    [
        ("refund", RefundRequest, refund_answer),
        ("cancel", CancelRequest, cancel_answer),
    ],
)
def test_a_made_up_message_id_is_the_one_the_answer_has_to_echo(
    call, model, answer
):
    def respond(document: str) -> Response:
        return Response(answer(message_id=model.from_xml(document).message_id))

    gateway, transport = client(respond)
    getattr(gateway, call)(remote_id="AB-1")
    assert len(sent(transport, model).message_id) == 32


def test_a_status_query_is_given_a_message_id_nothing_echoes_back():
    gateway, transport = client(status_answer(notification().signed(KEY)))
    gateway.status(order_id="5555")

    request = sent(transport, StatusRequest)
    assert len(request.message_id) == 32
    assert request.verify(KEY) is True


def test_an_answer_without_the_message_id_it_must_echo_does_not_parse():
    gateway, _ = client(
        "<transactionRefundResponse><serviceID>123456</serviceID>"
        "<refundStatus>SUCCESS</refundStatus></transactionRefundResponse>"
    )
    with pytest.raises(MissingElementError) as excinfo:
        gateway.refund(remote_id="AB-1", message_id=MESSAGE_ID)
    assert excinfo.value.names == ("messageID",)


def test_an_answer_nobody_verifies_is_still_read_strictly():
    gateway, _ = client(
        "<transactionRefundResponse><serviceID>123456</serviceID>"
        "<messageID>M-1</messageID></transactionRefundResponse>",
        verify_responses=False,
    )
    with pytest.raises(MissingElementError) as excinfo:
        gateway.refund(remote_id="AB-1", message_id=MESSAGE_ID)
    assert excinfo.value.names == ("refundStatus",)


def test_an_answer_whose_amount_changed_on_the_way_is_refused():
    tampered = dataclasses.replace(refund_response().signed(KEY), amount="1.00")
    gateway, _ = client(tampered.to_xml())
    with pytest.raises(ResponseVerificationError) as excinfo:
        gateway.refund(remote_id="AB-1", message_id=MESSAGE_ID)
    assert excinfo.value.response.amount == "1.00"


def test_a_status_answer_reporting_a_recurring_payment_verifies_in_place():
    payment = NotificationList.from_xml(RECURRING_ITN)[0].signed(KEY)
    parts = "123456|5555|AB-1|10.99|PLN|20260818120000|SUCCESS|INIT|CLIENT-HASH"
    assert payment.hash == hashlib.sha256(
        f"{parts}|{KEY}".encode("utf-8")
    ).hexdigest()

    gateway, _ = client(status_answer(payment))
    answer = gateway.status(order_id="5555")
    assert answer[0].recurring_data.recurring_action == "INIT"
    assert answer[0].recurring_data.client_hash == "CLIENT-HASH"


@pytest.mark.parametrize(
    "error",
    [ResponseVerificationError, ResponseMismatchError, GatewayStatusError],
)
def test_every_way_a_call_fails_is_one_kind_of_error(error):
    assert issubclass(error, GatewayError)
