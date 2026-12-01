"""
High-level Client for LINEPY

User-friendly API with event handling and convenient methods.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, List, Optional

from .base import BaseClient, LineException
from .config import Device

if TYPE_CHECKING:
    # Annotation-only: importing linepy.models pulls in the ~3000 generated
    # dataclasses (~320 ms), which merely importing the package should not pay.
    from .models import Chat, Contact, Message, Profile


class Client:
    """
    High-level LINE Client.

    A lightweight wrapper around BaseClient services.
    """

    def __init__(
        self,
        device: Device = "DESKTOPWIN",
        version: Optional[str] = None,
        system_name: str = "LINEPY",
        storage: Any = None,
    ):
        self.base = BaseClient(
            device=device, version=version, system_name=system_name, storage=storage
        )
        self._polling = False

    def close(self):
        """Close client"""
        self.base.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    @property
    def auth_token(self) -> Optional[str]:
        return self.base.auth_token

    @property
    def mid(self) -> Optional[str]:
        return self.base.mid

    @property
    def app_name(self) -> str:
        return self.base.app_name

    @property
    def talk(self):
        return self.base.talk

    @property
    def square(self):
        return self.base.square

    @property
    def channel(self):
        return self.base.channel

    @property
    def timeline(self):
        return self.base.timeline

    @property
    def liff(self):
        return self.base.liff

    @property
    def voom(self):
        return self.base.voom

    @property
    def obs(self):
        return self.base.obs

    @property
    def e2ee(self):
        return self.base.e2ee

    def on(self, event: str, callback: Optional[Callable] = None):
        """Register an event handler (delegates to the base client)."""
        return self.base.on(event, callback)

    def emit(self, event: str, *args, **kwargs):
        return self.base.emit(event, *args, **kwargs)

    def listen(self, talk: bool = True, square: bool = True):
        """Start the PUSH listen loop (see BaseClient.listen)."""
        return self.base.listen(talk=talk, square=square)

    def watch_chats(self, *chat_mids: str):
        """Register Square chats for :meth:`listen` (delegates to the base client)."""
        return self.base.watch_chats(*chat_mids)

    @property
    def push(self):
        return self.base.push

    @property
    def polling(self):
        return self.base.polling

    def start_push(
        self,
        chat_mids: List[str],
        on_event: Optional[Callable] = None,
        fetch_type: int = 1,
        services: Optional[List[int]] = None,
    ):
        """Start LEGY Push (delegates to the base client)."""
        return self.base.start_push(
            chat_mids, on_event=on_event, fetch_type=fetch_type, services=services
        )

    def stop_push(self):
        """Stop LEGY Push (delegates to the base client)."""
        return self.base.stop_push()

    def start_polling(
        self,
        chat_mids: List[str],
        on_event: Optional[Callable] = None,
        fetch_type: int = 2,
        on_error: Optional[Callable] = None,
    ):
        """Start high-frequency polling (delegates to the base client)."""
        return self.base.start_polling(
            chat_mids, on_event=on_event, fetch_type=fetch_type, on_error=on_error
        )

    def stop_polling(self):
        """Stop polling (delegates to the base client)."""
        return self.base.stop_polling()

    def login(
        self,
        auth_token: Any = None,
        email: Optional[str] = None,
        password: Optional[str] = None,
        qr: bool = False,
        keep_logged_in: bool = True,
        v3: Optional[bool] = None,
        skip_check: bool = False,
    ):
        """
        Login to LINE.

        Args:
            auth_token: Login with auth token (string, V3 JSON, dict, or AuthTokenCredential)
            email: Login with email
            password: Login with password
            qr: Login with QR code
            keep_logged_in: Keep logged in (save token)
            v3: Use v3 login flow (auto-detected if None)
            skip_check: Skip ``get_profile()`` validation in ``ready()``
        """
        if auth_token:
            return self.base.login_with_token(
                auth_token, save=keep_logged_in, skip_check=skip_check
            )
        elif email and password:
            return self.base.login_with_email(
                email, password, v3=v3, save=keep_logged_in, skip_check=skip_check
            )
        elif qr:
            return self.base.login_with_qr(
                v3=v3, save=keep_logged_in, skip_check=skip_check
            )
        else:
            if not self.base.auto_login():
                return self.base.login_with_qr(
                    v3=v3, save=keep_logged_in, skip_check=skip_check
                )

    def login_with_email(
        self,
        email: str,
        password: str,
        pincode: str = "114514",
        e2ee: bool = True,
        v3: Optional[bool] = None,
        skip_check: bool = False,
    ) -> str:
        """Login with email/password (delegates to the base client)."""
        return self.base.login_with_email(
            email,
            password,
            pincode=pincode,
            e2ee=e2ee,
            v3=v3,
            skip_check=skip_check,
        )

    def login_with_qr(
        self,
        v3: Optional[bool] = None,
        save: bool = True,
        skip_check: bool = False,
    ) -> str:
        """Login with a QR code (delegates to the base client)."""
        return self.base.login_with_qr(v3=v3, save=save, skip_check=skip_check)

    def login_with_token(
        self,
        auth_token: Any,
        save: bool = True,
        skip_check: bool = False,
    ):
        """Login with an existing auth token (delegates to the base client)."""
        return self.base.login_with_token(
            auth_token, save=save, skip_check=skip_check
        )

    # ========== Profile ==========

    def get_profile(self) -> Profile:
        """Get user profile"""
        return self.base.talk.get_profile()

    # ========== Contacts ==========

    def get_contact(self, mid: str) -> Contact:
        """Get contact info"""
        return self.base.talk.get_contact(mid)

    def get_contacts(self, mids: List[str]) -> List[Contact]:
        """Get contacts info"""
        return self.base.talk.get_contacts(mids)

    def get_all_friends(self) -> List[Contact]:
        """Get all friends (contacts) on the account."""
        mids = self.base.talk.get_all_contact_ids()
        if not mids:
            return []
        return self.get_contacts(mids)

    # ========== Chats (Group/Room) ==========

    def get_chat(self, mid: str) -> Chat:
        """Get chat (group/room) info"""
        chats = self.get_chats([mid])
        if chats:
            return chats[0]
        raise LineException(-1, "Chat not found")

    def get_chats(self, mids: List[str]) -> List[Chat]:
        """Get chats info"""
        resp = self.base.talk.get_chats(mids, with_members=True, with_invitees=True)
        return resp.chats if resp and resp.chats else []

    def get_all_chats(self) -> List[Chat]:
        """Get all chats (groups/rooms) the account is a member of or
        invited to."""
        resp = self.base.talk.get_all_chat_mids()
        mids = list(dict.fromkeys(
            (resp.member_chat_mids or []) + (resp.invited_chat_mids or [])
        ))
        if not mids:
            return []
        return self.get_chats(mids)

    def get_group(self, mid: str) -> Chat:
        """Alias for get_chat"""
        return self.get_chat(mid)

    def get_room(self, mid: str) -> Chat:
        """Alias for get_chat"""
        return self.get_chat(mid)

    # ========== Messaging ==========

    def send_message(self, to: str, text: str) -> Message:
        """
        Send a text message.

        Args:
            to: Target mid (user/group/room)
            text: Message text

        Returns:
            Sent message object
        """
        return self.base.send_message(to, text)

    def send_image(self, to: str, path: str) -> str:
        """
        Send an image.

        Args:
            to: Target mid (Square Chat)
            path: Path to image file

        Returns:
            Object ID
        """
        return self.base.send_image(to, path)

    def send_video(self, to: str, path: str) -> str:
        """
        Send a video.

        Args:
            to: Target mid (Square Chat)
            path: Path to video file

        Returns:
            Object ID
        """
        return self.base.send_video(to, path)

    def send_audio(self, to: str, path: str) -> str:
        """
        Send an audio.

        Args:
            to: Target mid (Square Chat)
            path: Path to audio file

        Returns:
            Object ID
        """
        return self.base.send_audio(to, path)

    def send_file(self, to: str, path: str, filename: Optional[str] = None) -> str:
        """
        Send a file.

        Args:
            to: Target mid (Square Chat)
            path: Path to file
            filename: Optional filename override

        Returns:
            Object ID
        """
        return self.base.send_file(to, path, filename=filename)
