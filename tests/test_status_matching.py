"""Edge cases of matching a status answer to the query that asked for it.

A query names a payment by one identifier or by both, and the answer is a list,
so a match can fail halfway: on the second identifier, on the second payment,
or on the list itself when it reports no payment at all. What has to hold is
that only what the query named is compared, that every payment is compared, and
that an answer nobody with the key signed is never reported as a mere mismatch.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from bluemedia import (
    SUCCESS,
    Client,
    Notification,
    NotificationList,
    ResponseMismatchError,
    ResponseVerificationError,
    StatusRequest,
)

KEY = "9dfc5eb3d1b2f4e0"
OTHER_KEY = "another-shared-key"
SERVICE_ID = "123456"
OTHER_SERVICE_ID = "999"


class Response:
    def __init__(self, text: str, status_code: int = 200) -> None:
        self.text = text
        self.status_code = status_code


class Transport:
    def __init__(self, response: Response) -> None:
        self.response = response

    def post(self, url, *, content, headers, timeout):
        return self.response


def payment(key: str = KEY, **overrides: Any) -> Notification:
    message = Notification(
        service_id=SERVICE_ID,
        order_id="5555",
        remote_id="AB-1",
        amount="10.99",
        currency="PLN",
        payment_date="20260818120000",
        payment_status=SUCCESS,
    )
    return dataclasses.replace(message, **overrides).signed(key)


def client(
    *payments: Notification,
    listed_as: str = SERVICE_ID,
    service_id: str = SERVICE_ID,
    **kwargs: Any,
) -> Client:
    document = NotificationList(
        service_id=listed_as, notifications=payments
    ).to_xml()
    return Client(service_id, KEY, http=Transport(Response(document)), **kwargs)


def test_a_query_naming_both_identifiers_accepts_the_payment_having_both():
    answer = client(payment()).status(order_id="5555", remote_id="AB-1")
    assert [entry.remote_id for entry in answer] == ["AB-1"]


@pytest.mark.parametrize(
    ("reported", "field", "expected", "found"),
    [
        ({"order_id": "5556"}, "orderID", "5555", "5556"),
        ({"remote_id": "AB-2"}, "remoteID", "AB-1", "AB-2"),
        (
            {"order_id": "5556", "remote_id": "AB-2"},
            "orderID",
            "5555",
            "5556",
        ),
    ],
    ids=["another order", "another remote payment", "neither matches"],
)
def test_one_matching_identifier_does_not_excuse_the_other(
    reported, field, expected, found
):
    gateway = client(payment(**reported))
    with pytest.raises(ResponseMismatchError) as excinfo:
        gateway.status(order_id="5555", remote_id="AB-1")

    assert excinfo.value.field == field
    assert excinfo.value.expected == expected
    assert excinfo.value.found == found


@pytest.mark.parametrize(
    "query",
    [
        {"order_id": "5555", "remote_id": ""},
        {"order_id": "   ", "remote_id": "AB-1"},
    ],
    ids=["empty remote id", "blank order id"],
)
def test_an_identifier_holding_nothing_is_not_compared(query):
    assert len(client(payment()).status(**query)) == 1


@pytest.mark.parametrize(
    "query",
    [{"order_id": "  5555  "}, {"remote_id": " AB-1 "}],
    ids=["order id", "remote id"],
)
def test_padding_around_an_identifier_is_not_a_mismatch(query):
    assert len(client(payment()).status(**query)) == 1


def test_padding_around_the_configured_service_id_is_not_a_mismatch():
    gateway = client(payment(), service_id=f" {SERVICE_ID} ")
    assert len(gateway.status(order_id="5555")) == 1


def test_identifiers_differing_only_in_case_name_different_payments():
    with pytest.raises(ResponseMismatchError) as excinfo:
        client(payment()).status(remote_id="ab-1")
    assert excinfo.value.expected == "ab-1"
    assert excinfo.value.found == "AB-1"


def test_every_attempt_at_the_order_asked_about_comes_back():
    gateway = client(payment(), payment(remote_id="AB-2"))
    answer = gateway.status(order_id="5555")
    assert [entry.remote_id for entry in answer] == ["AB-1", "AB-2"]


def test_a_stray_payment_behind_a_matching_one_is_refused():
    stray = payment(order_id="5556", remote_id="AB-2")
    with pytest.raises(ResponseMismatchError) as excinfo:
        client(payment(), stray).status(order_id="5555")

    assert excinfo.value.found == "5556"
    assert excinfo.value.response == stray


def test_a_prepared_query_is_matched_like_loose_fields():
    request = StatusRequest(
        service_id=SERVICE_ID, message_id="M-1", order_id="5555"
    )
    assert len(client(payment()).status(request)) == 1
    with pytest.raises(ResponseMismatchError) as excinfo:
        client(payment(order_id="5556")).status(request)
    assert excinfo.value.field == "orderID"


@pytest.mark.parametrize("verify_responses", [True, False])
def test_an_empty_list_for_another_service_is_still_refused(verify_responses):
    gateway = client(
        listed_as=OTHER_SERVICE_ID, verify_responses=verify_responses
    )
    with pytest.raises(ResponseMismatchError) as excinfo:
        gateway.status(order_id="5555")

    assert excinfo.value.field == "serviceID"
    assert isinstance(excinfo.value.response, NotificationList)
    assert excinfo.value.response.service_id == OTHER_SERVICE_ID


def test_another_service_is_reported_before_another_order():
    gateway = client(
        payment(service_id=OTHER_SERVICE_ID, order_id="5556"),
        listed_as=OTHER_SERVICE_ID,
    )
    with pytest.raises(ResponseMismatchError) as excinfo:
        gateway.status(order_id="5555")
    assert excinfo.value.field == "serviceID"


def test_a_forged_answer_for_another_service_is_a_verification_failure():
    gateway = client(
        payment(OTHER_KEY, service_id=OTHER_SERVICE_ID),
        listed_as=OTHER_SERVICE_ID,
    )
    with pytest.raises(ResponseVerificationError):
        gateway.status(order_id="5555")


def test_the_whole_list_is_verified_before_any_payment_is_matched():
    gateway = client(payment(order_id="5556"), payment(OTHER_KEY))
    with pytest.raises(ResponseVerificationError) as excinfo:
        gateway.status(order_id="5555")
    assert excinfo.value.response.order_id == "5555"
