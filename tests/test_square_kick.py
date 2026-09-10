#!/usr/bin/env python3
"""SquareService.deleteOtherFromSquare.

This method called `self.client.checkAndGetValue(...)`, a method that does
not exist anywhere in linepy -- BaseClient has no such method, and never
did. Any call raised AttributeError. Nothing in the test suite exercised
it, so it stayed broken; line_bot/modules/ban_handler.py's kick-on-ban
feature (and admin.py's moderation flows, had they used it) called straight
into that AttributeError the moment kick_banned=True was ever turned on.
"""

import os
import tempfile

import pytest

from linepy.base import BaseClient
from linepy.models import GetSquareMemberResponse, SquareMember


@pytest.fixture
def client():
    return BaseClient(
        device="DESKTOPMAC", storage=os.path.join(tempfile.mkdtemp(), "s.json")
    )


def test_delete_other_from_square_updates_membership_state(client):
    calls = {}

    client.square.getSquareMember = lambda mid: GetSquareMemberResponse(
        square_member=SquareMember(square_member_mid=mid, revision=7)
    )

    def fake_update(updated_attrs, updated_pref_attrs, member_mid, square_mid,
                     revision, **kw):
        calls["args"] = (updated_attrs, updated_pref_attrs, member_mid, square_mid, revision)
        calls["kw"] = kw
        return "OK"

    client.square.updateSquareMember = fake_update

    result = client.square.deleteOtherFromSquare("sSQUARE", "pMEMBER")

    assert result == "OK"
    assert calls["args"] == ([5], [], "pMEMBER", "sSQUARE", 7)
    assert calls["kw"] == {"membershipState": 5}  # SquareMembershipState.KICK_OUT


def test_delete_other_from_square_raises_without_a_revision(client):
    client.square.getSquareMember = lambda mid: GetSquareMemberResponse(square_member=None)

    with pytest.raises(ValueError):
        client.square.deleteOtherFromSquare("sSQUARE", "pMEMBER")
