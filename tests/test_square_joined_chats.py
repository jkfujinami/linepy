# -*- coding: utf-8 -*-
"""Tests for SquareService endpoint and SquareHelper.get_joined_square_chats."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from linepy.helpers.square import SquareHelper
from linepy.models.generated import (
    FetchMyEventsResponse,
    SquareChat,
    SquareEvent,
    SquareEventNotifiedCreateSquareChatMember,
    SquareEventPayload,
)
from linepy.services.square import SquareService


def test_square_service_uses_canonical_sq1_endpoint():
    assert SquareService.ENDPOINT == "/SQ1"


def test_get_joined_square_chats_extracts_paginates_and_deduplicates():
    chat_a = SquareChat(square_chat_mid="m_a", square_mid="em_1", name="Main")
    chat_b = SquareChat(square_chat_mid="m_b", square_mid="em_1", name="Sub")
    chat_a_dup = SquareChat(square_chat_mid="m_a", square_mid="em_1", name="Main")

    page1 = FetchMyEventsResponse(
        events=[
            SquareEvent(
                payload=SquareEventPayload(
                    notified_create_square_chat_member=SquareEventNotifiedCreateSquareChatMember(
                        chat=chat_a
                    )
                )
            ),
            # Unrelated event without notified_create_square_chat_member
            SquareEvent(payload=SquareEventPayload()),
        ],
        sync_token="sync-1",
        continuation_token="cont-1",
    )
    page2 = FetchMyEventsResponse(
        events=[
            SquareEvent(
                payload=SquareEventPayload(
                    notified_create_square_chat_member=SquareEventNotifiedCreateSquareChatMember(
                        chat=chat_b
                    )
                )
            ),
            SquareEvent(
                payload=SquareEventPayload(
                    notified_create_square_chat_member=SquareEventNotifiedCreateSquareChatMember(
                        chat=chat_a_dup
                    )
                )
            ),
        ],
        sync_token="sync-2",
        continuation_token=None,
    )

    mock_square = MagicMock()
    mock_square.fetchMyEvents.side_effect = [page1, page2]
    mock_client = SimpleNamespace(square=mock_square)

    helper = SquareHelper(mock_client)
    chats = helper.get_joined_square_chats(limit=200)

    assert [c.square_chat_mid for c in chats] == ["m_a", "m_b"]
    assert mock_square.fetchMyEvents.call_count == 2
    first_call = mock_square.fetchMyEvents.call_args_list[0].kwargs
    second_call = mock_square.fetchMyEvents.call_args_list[1].kwargs
    assert first_call == {
        "subscriptionId": None,
        "syncToken": None,
        "continuationToken": None,
        "limit": 200,
    }
    assert second_call == {
        "subscriptionId": None,
        "syncToken": "sync-1",
        "continuationToken": "cont-1",
        "limit": 200,
    }


def test_get_joined_square_chats_stops_on_repeated_continuation_token():
    page = FetchMyEventsResponse(
        events=[],
        sync_token="sync-1",
        continuation_token="same-token",
    )
    mock_square = MagicMock()
    mock_square.fetchMyEvents.side_effect = [page, page]
    helper = SquareHelper(SimpleNamespace(square=mock_square))

    chats = helper.get_joined_square_chats(limit=50)
    assert chats == []
    assert mock_square.fetchMyEvents.call_count == 2
