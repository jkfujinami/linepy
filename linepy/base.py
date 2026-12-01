"""
Base Client for LINEPY

Low-level API client that handles authentication and service calls.
"""

import logging
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Union

from .auth.storage import BaseStorage, FileStorage, TokenManager
from .config import Device, build_app_name, get_device_details, get_mid_type
from .exceptions import LineException
from .transport import RequestClient

if TYPE_CHECKING:
    from .realtime.polling import PollingManager
    from .realtime.push import PushManager

logger = logging.getLogger("linepy.client")


class BaseClient:
    """
    Low-level LINE API Client.

    Handles:
    - Device configuration
    - Authentication
    - Thrift RPC calls
    - Token persistence

    Example:
        # Create client with auto-login from saved token
        client = BaseClient(device="DESKTOPWIN", storage_path=".linepy.json")

        if not client.auto_login():
            client.login_with_qr()  # QRコードでログイン

        profile = client.get_profile()
    """

    def __init__(
        self,
        device: Device = "DESKTOPWIN",
        version: Optional[str] = None,
        system_name: str = "LINEPY",
        storage: Optional[Union[BaseStorage, str]] = None,
    ):
        """
        Initialize LINE client.

        Args:
            device: Device type (DESKTOPWIN, DESKTOPMAC, ANDROID, IOS, etc.)
            version: Optional custom app version
            system_name: Device name shown in LINE
            storage: Storage backend or path to storage file
                     - None: Use default FileStorage (.linepy_storage.json)
                     - str: Path to storage file
                     - BaseStorage: Custom storage backend
        """
        details = get_device_details(device, version)
        if not details:
            raise ValueError(f"Unsupported device: {device}")

        self.device = device
        self.device_details = details
        self.app_name = build_app_name(details)
        self.system_name = system_name

        self.request = RequestClient(
            device_name=self.app_name,
            system_name=system_name,
        )

        # Initialize storage
        if storage is None:
            self.storage = FileStorage()
        elif isinstance(storage, str):
            self.storage = FileStorage(storage)
        else:
            self.storage = storage

        self.token_manager = TokenManager(self.storage)

        # Wire LEGY transport token-lifecycle hooks (Phase 1 Step 2.3)
        self.request.on_next_access = self._on_next_access_token
        self.request.refresh_hook = self._legy_refresh_hook
        self.request.on_unauthorized = self._on_unauthorized_device

        # Imported here rather than at module scope so that `import linepy`
        # stays cheap: the service modules pull in linepy.models.generated
        # (~3000 dataclasses, ~320 ms), a cost only someone who actually
        # builds a client should pay.
        from .auth.login import Login
        from .crypto.e2ee import E2EE
        from .helpers.square import SquareHelper
        from .services.auth import AuthService
        from .services.channel import ChannelService
        from .services.liff import LiffService
        from .services.obs import ObsService
        from .services.square import SquareService
        from .services.sync import SyncService
        from .services.talk import TalkService
        from .services.timeline import TimelineService
        from .services.voom import VoomService

        self.login_handler = Login(self)
        self.e2ee = E2EE(self)

        # Thrift RPC services
        self.talk = TalkService(self)
        self.sync = SyncService(self)
        self.square = SquareService(self)
        self.channel = ChannelService(self)
        self.auth_service = AuthService(self)

        # REST services
        self.timeline = TimelineService(self)
        self.obs = ObsService(self)
        self.liff = LiffService(self)
        self.voom = VoomService(self)

        # High-level helpers
        self.square_helper = SquareHelper(self)

        # Realtime receivers (lazy init)
        self.push: Optional["PushManager"] = None
        self.polling: Optional["PollingManager"] = None

        # Chats the PUSH/polling loop should watch (see ``listen``)
        self._watch_chat_mids: List[str] = []

        # User state
        self.auth_token: Optional[str] = None
        self.mid: Optional[str] = None
        self.profile: Optional[Dict] = None

        # Event callbacks
        self._callbacks: Dict[str, List[Callable]] = {}

    # ========== Login Methods ==========

    def login_with_email(
        self,
        email: str,
        password: str,
        pincode: str = "114514",
        e2ee: bool = True,
        v3: Optional[bool] = None,
        save: bool = True,
        skip_check: bool = False,
    ) -> str:
        """
        Login with email and password.

        Args:
            email: LINE account email
            password: Account password
            pincode: 6-digit PIN code for verification
            e2ee: Enable E2EE login (v1 flow only; v2 is always E2EE)
            v3: Use v3/loginV2 flow (auto-detected from device if None)
            save: Save auth token, refresh token, expire, and MID to storage
            skip_check: Skip ``get_profile()`` check in ``ready()``

        Returns:
            Auth token
        """
        auth_token = self.login_handler.login_with_email(
            email=email,
            password=password,
            pincode=pincode,
            e2ee=e2ee,
            v3=v3,
        )
        self.set_auth_token(auth_token, save=save)

        # Persist refresh_token/expire captured during the E2EE handshake
        # (loginV2 path) or via the outer login_result plumbing.
        last_response = getattr(self.login_handler, "_last_login_response", None)
        if save and last_response:
            self.token_manager.save_login_result(last_response)

        # 本家's withPassword() unconditionally verifies the just-installed
        # E2EE login key against the server after every successful login.
        try:
            self.e2ee.verify_login_key()
        except Exception as exc:
            logger.warning("verify_login_key failed: %s", exc)

        # Validate & emit "ready" (synced with linejs Login.ready)
        self.login_handler.ready(skip_check=skip_check)

        # Save MID
        if save and self.mid:
            self.token_manager.mid = self.mid

        if self.profile is not None:
            logger.info("Logged in as: %s", getattr(self.profile, "display_name", self.mid))
        return auth_token

    def login_with_qr(
        self,
        v3: Optional[bool] = None,
        save: bool = True,
        skip_check: bool = False,
    ) -> str:
        """
        Login with QR code.

        Args:
            v3: Use v3 login (auto-detected if None)
            save: Save token to storage
            skip_check: Skip ``get_profile()`` check in ``ready()``

        Returns:
            Auth token
        """
        auth_token = self.login_handler.login_with_qr(v3=v3)
        self.set_auth_token(auth_token, save=save)

        # Save login result (for refresh token, expire, mid, qr_cert)
        last_response = getattr(self.login_handler, "_last_login_response", None)
        if save and last_response:
            self.token_manager.save_login_result(last_response)

        # 本家's withQrCode() unconditionally verifies the just-installed
        # E2EE login key against the server after every successful login.
        try:
            self.e2ee.verify_login_key()
        except Exception as exc:
            logger.warning("verify_login_key failed: %s", exc)

        # Validate & emit "ready" (synced with linejs Login.ready)
        self.login_handler.ready(skip_check=skip_check)

        # Save MID
        if save and self.mid:
            self.token_manager.mid = self.mid

        if self.profile is not None:
            logger.info("Logged in as: %s", getattr(self.profile, "display_name", self.mid))
        return auth_token

    def login_with_token(
        self,
        auth_token: Any,
        save: bool = True,
        skip_check: bool = False,
    ):
        """
        Login with existing auth token (raw string, V3 JSON, two-line JWT,
        dict, or ``AuthTokenCredential`` -- synced with linejs ``parseAuthTokenInput``).

        Args:
            auth_token: LINE auth token or credential object/JSON
            save: Save token/refresh_token/expire to storage
            skip_check: Skip ``get_profile()`` check in ``ready()``
        """
        self.login_handler.login_with_token(auth_token, save=save)

        # Validate & emit "ready"
        self.login_handler.ready(skip_check=skip_check)

        # Save MID
        if save and self.mid:
            self.token_manager.mid = self.mid

        if self.profile is not None:
            logger.info("Logged in as: %s", getattr(self.profile, "display_name", self.mid))

    def auto_login(self, auto_refresh: bool = True) -> bool:
        """
        Automatically login using saved token.

        If the stored access token has expired on a secondary device and a
        ``refresh_token`` is stored, automatically refreshes before giving up.

        Returns:
            True if login was successful, False if no valid token
        """
        from .config import PRIMARY_DEVICES

        token = self.token_manager.auth_token
        if not self.token_manager.is_token_valid():
            if (
                auto_refresh
                and self.device not in PRIMARY_DEVICES
                and self.token_manager.refresh_token
            ):
                try:
                    if token:
                        self.set_auth_token(token, save=False)
                    token = self.refresh_access_token()
                except Exception as exc:
                    logger.warning("Auto-login token refresh failed: %s", exc)
                    return False
            else:
                return False

        if not token:
            return False

        try:
            self.set_auth_token(token, save=False)

            # Verify token by getting profile and emit "ready"
            self.login_handler.ready(skip_check=False)

            if self.profile is not None:
                logger.info("Auto-logged in as: %s", getattr(self.profile, "display_name", self.mid))
            return True
        except Exception as e:
            logger.warning("Auto-login failed: %s", e)
            return False

    def logout(self, clear_storage: bool = True, remote: bool = False):
        """
        Logout and optionally clear stored credentials.

        Args:
            clear_storage: Clear stored tokens
            remote: Also call server-side ``logoutZ`` (/RS4) matching linejs
        """
        if remote and self.auth_token:
            try:
                self.auth_service.logout_z()
            except Exception as exc:
                logger.warning("Remote logoutZ failed: %s", exc)

        self.stop_push()
        self.stop_polling()

        old_profile = self.profile
        self.auth_token = None
        self.mid = None
        self.profile = None
        self.request.auth_token = None
        self.request._legy_transport = None

        if clear_storage:
            self.token_manager.clear()

        if old_profile is not None:
            self.emit("end", old_profile)

    def close(self):
        """Close client connections"""
        self.request.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    # ========== Authentication ==========

    @property
    def is_logged_in(self) -> bool:
        """Check if client is logged in"""
        return self.auth_token is not None

    def set_auth_token(self, token: str, save: bool = True):
        """Set authentication token for requests and emit ``update:authtoken``."""
        self.auth_token = token
        self.request.auth_token = token
        if save:
            self.token_manager.auth_token = token
        self.emit("update:authtoken", token)

    def _on_next_access_token(self, token: str) -> None:
        """Handle server-issued ``x-line-next-access`` rotation."""
        if token and token != self.auth_token:
            self.set_auth_token(token)

    def _on_unauthorized_device(self) -> None:
        """Handle ``NOT_AUTHORIZED_DEVICE`` matching linejs (clear token & emit ``end``)."""
        old_profile = self.profile
        self.auth_token = None
        self.request.auth_token = None
        self.request._legy_transport = None
        if old_profile is not None:
            self.emit("end", old_profile)

    def _legy_refresh_hook(self) -> bool:
        """Refresh callback invoked when a request hits MUST_REFRESH_V3_TOKEN."""
        from .config import PRIMARY_DEVICES

        if self.device in PRIMARY_DEVICES:
            return False
        if not self.token_manager.refresh_token:
            return False
        try:
            old = self.auth_token
            new_token = self.refresh_access_token()
            return bool(new_token) and new_token != old
        except Exception:
            return False

    def refresh_access_token(self) -> str:
        """
        Refresh the current access token (synced with linejs ``AuthService.tryRefreshToken``).

        Using the stored refresh token, fetches a new access token and persists
        the rotated refresh token and new expiration timestamp.

        NOTE: Disabled for Primary Devices (ANDROID, IOS) to avoid
        session conflicts with the actual physical device.

        Returns:
            New access token string
        """
        import time

        from .config import PRIMARY_DEVICES

        if self.device in PRIMARY_DEVICES:
            logger.warning(
                "Token refresh is DISABLED for primary device (%s): refreshing would "
                "invalidate the session on the physical phone. Extract a new token via ADB.",
                self.device,
            )
            # Return current token as is (effectively doing nothing)
            return self.auth_token if self.auth_token else ""

        refresh_token = self.token_manager.refresh_token
        if not refresh_token:
            raise LineException(0, "No refresh token available")

        try:
            response = self.auth_service.refresh(refresh_token)

            new_access_token = response.access_token
            new_refresh_token = response.refresh_token

            if new_access_token:
                logger.info("Access token refreshed")
                self.set_auth_token(new_access_token)
                # Ensure LEGY session key renegotiates with the refreshed token
                self.request._legy_transport = None

            if new_refresh_token:
                logger.info("Refresh token updated")
                self.token_manager.refresh_token = new_refresh_token

            duration = getattr(response, "duration_until_refresh_in_sec", 0) or 0
            issued_at = getattr(response, "token_issue_time_epoch_sec", 0) or 0
            if duration > 0:
                base_ts = issued_at if issued_at > 0 else int(time.time())
                self.token_manager.expire = base_ts + duration

            return new_access_token or ""

        except Exception as e:
            raise LineException(0, f"Failed to refresh token: {e}")

    # ========== Push (Realtime Events) ==========

    def start_push(
        self,
        chat_mids: List[str],
        on_event: Optional[Callable] = None,
        fetch_type: int = 1,
        services: Optional[List[int]] = None,
    ):
        """
        Start LEGY Push for realtime event reception.

        Args:
            chat_mids: Square chat MIDs to watch
            on_event: Callback function(service_type, event_data)
            fetch_type: 1=Default (Sync), 2=Prefetch By Server
            services: PUSH service ids (default: Square only)
        """
        from .realtime.push import PushManager
        from .realtime.push.data import ServiceType

        if self.push is None:
            self.push = PushManager(self)

        for mid in chat_mids:
            self.push.add_watched_chat(mid)

        if on_event:
            self.push.on_event = on_event

        self.push.start(
            fetch_type=fetch_type,
            services=list(services) if services is not None else [ServiceType.SQUARE],
        )

    def stop_push(self):
        """Stop LEGY Push."""
        if self.push:
            self.push.stop()

    # ========== Polling (High-frequency alternative) ==========

    def start_polling(
        self,
        chat_mids: List[str],
        on_event: Callable = None,
        fetch_type: int = 2,
        on_error: Optional[Callable[[str, Exception], None]] = None,
    ):
        """
        Start high-frequency polling for Square events.

        Alternative to Push connection. Creates one thread per chat
        for maximum throughput.

        Args:
            chat_mids: Square chat MIDs to watch
            on_event: Callback function(service_type, event_data)
            fetch_type: 1=Default, 2=Prefetch By Server (recommended)
            on_error: Callback function(chat_mid, exception), called
                whenever a watched chat's fetch fails (e.g. a 404 after
                being kicked). See PollingManager.start / ChatWorker for
                what this does and doesn't do on its own.
        """
        from .realtime.polling import PollingManager

        if self.polling is None:
            self.polling = PollingManager(self)

        self.polling.start(
            watched_chats=chat_mids,
            on_event=on_event,
            fetch_type=fetch_type,
            on_error=on_error,
        )

    def stop_polling(self):
        """Stop polling."""
        if self.polling:
            self.polling.stop()

    # ========== Service Calls ==========

    def _call_service(
        self,
        path: str,
        method: str,
        params: List = None,
        protocol: int = 4,
        timeout: Optional[float] = None,
    ) -> Any:
        """
        Make a Thrift RPC call using linejs-style params.

        Args:
            path: API endpoint
            method: Method name
            params: Parameters in [[type, field_id, value], ...] format
            protocol: Thrift protocol (3=binary, 4=compact)
            timeout: Request timeout

        Returns:
            Response data
        """
        from .protocol.thrift import write_thrift

        if params is None:
            params = []

        # Generate Thrift request data
        data = write_thrift(params, method, protocol)

        # Send request
        response = self.request.request(
            path=path,
            data=data,
            protocol=protocol,
            timeout=timeout,
        )

        # Check for error
        if isinstance(response, dict) and "error" in response:
            err = response["error"]
            raise LineException(
                code=err.get("code", -1),
                message=err.get("message", "Unknown error"),
                metadata=err.get("metadata"),
            )

        return response

    # ========== Talk Service ==========

    def get_profile(self) -> Any:
        """Get user profile"""
        return self.talk.get_profile()

    def get_reqseq(self) -> int:
        """Next request sequence number (persisted)."""
        return self.token_manager.get_next_reqseq("talk")

    # Message relation / service codes for replies (Phase 2 Step 5.2)
    _REPLY_RELATION_TYPE = 3   # MessageRelationType.REPLY
    _TALK_SERVICE_CODE = 1     # ServiceCode.TALK

    def send_message(
        self,
        to: str,
        text: Optional[str] = None,
        content_type: int = 0,
        content_metadata: Optional[Dict[str, str]] = None,
        related_message_id: Optional[str] = None,
        location=None,
        chunks: Optional[List[bytes]] = None,
        e2ee: Optional[bool] = None,
    ) -> Any:
        """
        Send a message with automatic E2EE encryption and failover.

        Faithful port of 本家 ``TalkService.sendMessage``:
        * When ``e2ee`` is requested for text/location and no chunks are given,
          the payload is encrypted via the E2EE engine and re-sent as chunks.
        * A plain send that fails with an ``E2EE`` error automatically retries
          with ``e2ee=True`` (only when ``e2ee`` was left unspecified).
        * ``related_message_id`` adds REPLY relation metadata.
        """
        content_metadata = dict(content_metadata or {})

        # Encrypt-and-resend pass.
        if e2ee and not chunks and (location is not None or text is not None):
            enc_chunks = self.e2ee.encrypt_e2ee_message(
                to, text if text is not None else location, content_type
            )
            meta = dict(content_metadata)
            meta.update({
                "e2eeVersion": "2",
                "contentType": str(content_type or 0),
                "e2eeMark": "2",
            })
            return self.send_message(
                to=to,
                content_type=content_type,
                content_metadata=meta,
                related_message_id=related_message_id,
                chunks=enc_chunks,
                e2ee=e2ee,
            )

        message_fields = [
            [11, 2, to],
            [8, 15, content_type or 0],
        ]
        if text is not None:
            message_fields.append([11, 10, text])
        if content_metadata:
            message_fields.append([13, 18, content_metadata])
        if chunks:
            message_fields.append([15, 20, [11, list(chunks)]])
        if related_message_id is not None:
            message_fields.append([11, 21, related_message_id])
            message_fields.append([8, 22, self._REPLY_RELATION_TYPE])
            message_fields.append([8, 24, self._TALK_SERVICE_CODE])

        params = [[8, 1, self.get_reqseq()], [12, 2, message_fields]]

        try:
            return self._call_service(path="/S4", method="sendMessage", params=params)
        except Exception as error:
            if e2ee is None and "E2EE" in str(getattr(error, "message", error)):
                return self.send_message(
                    to=to,
                    text=text,
                    content_type=content_type,
                    content_metadata=content_metadata,
                    related_message_id=related_message_id,
                    location=location,
                    chunks=chunks,
                    e2ee=True,
                )
            raise

    # ========== Media sending ==========
    # 本家 (linejs) の Square#sendImage/#sendVideo/#sendAudio と同じ流儀:
    # OBS へ oid 無し (reqseq モード) でアップロードすると、サーバ側が
    # メッセージ自体を生成してくれる。そのため別途 sendMessage は不要。
    # (linejs: packages/linejs/client/features/square/mod.ts の #sendMedia)

    def send_image(self, to: str, path, filename: Optional[str] = None) -> Any:
        """
        Send an image.

        Args:
            to: Target mid. Square chat (``m...``) uploads plain to OBS;
                Talk (``u.../c...``) goes through E2EE media upload.
            path: File path, or raw bytes.
            filename: Optional filename override.

        Returns:
            Upload result (dict with objId/objHash for square chats).
        """
        return self._send_media(to, path, "image", filename=filename)

    def send_video(self, to: str, path, filename: Optional[str] = None) -> Any:
        """Send a video. See :meth:`send_image` for target format."""
        return self._send_media(to, path, "video", filename=filename)

    def send_audio(self, to: str, path, filename: Optional[str] = None) -> Any:
        """Send an audio/voice message. See :meth:`send_image` for target format."""
        return self._send_media(to, path, "audio", filename=filename)

    def send_file(self, to: str, path, filename: Optional[str] = None) -> Any:
        """Send a file. See :meth:`send_image` for target format."""
        return self._send_media(to, path, "file", filename=filename)

    def _send_media(
        self,
        to: str,
        path,
        content_type: str,
        filename: Optional[str] = None,
    ) -> Any:
        """Internal media sender.

        Square chats (``m...``) upload plain to OBS; Talk targets (``u...`` /
        ``c...``) go through E2EE media upload.
        """
        if to.startswith("m"):
            return self.obs.upload_obj_square_chat(
                square_chat_mid=to,
                path_or_bytes=path,
                content_type=content_type,
                filename=filename,
            )
        if to[:1] in ("u", "c"):
            if isinstance(path, (bytes, bytearray)):
                data = bytes(path)
            else:
                with open(path, "rb") as f:
                    data = f.read()
                if not filename:
                    import os as _os
                    filename = _os.path.basename(path)
            return self.obs.upload_media_by_e2ee(
                data=data, o_type=content_type, to=to, filename=filename
            )
        raise NotImplementedError(
            "Media sending supports Square chats (m...) and Talk (u.../c...) only"
        )

    # ========== Compact message protocol (/CA5, /ECA5) ==========

    def send_compact_message(
        self,
        to: str,
        text: Optional[str] = None,
        chunks: Optional[List[bytes]] = None,
        e2ee: Optional[bool] = None,
    ):
        """Send via the fast compact protocol, with E2EE failover (codes 82/99)."""
        if chunks or e2ee is True:
            return self.send_compact_e2ee_message(to=to, text=text, chunks=chunks)
        if text is None:
            raise ValueError("send_compact_message requires text or chunks")
        try:
            return self.send_compact_plain_message(to, text)
        except Exception as error:
            code = getattr(error, "code", None)
            if e2ee is None and code in (82, 99):
                return self.send_compact_e2ee_message(to=to, text=text)
            raise

    def send_compact_plain_message(self, to: str, text: str):
        from .protocol.compact import (
            COMPACT_PLAIN_MESSAGE_ENDPOINT,
            decode_compact_message_response,
            pack_compact_plain_message,
        )

        seq_id = self.get_reqseq()
        body = pack_compact_plain_message(seq_id, to, text)
        raw = self.request.compact_request(COMPACT_PLAIN_MESSAGE_ENDPOINT, seq_id, body)
        return decode_compact_message_response(raw)

    def send_compact_e2ee_message(
        self, to: str, text: Optional[str] = None, chunks: Optional[List[bytes]] = None
    ):
        from .protocol.compact import (
            COMPACT_E2EE_MESSAGE_ENDPOINT,
            decode_compact_message_response,
            pack_compact_e2ee_message,
        )

        if not chunks:
            if text is None:
                raise ValueError("send_compact_e2ee_message requires text or chunks")
            chunks = self.e2ee.encrypt_e2ee_message(to, text)
        seq_id = self.get_reqseq()
        body = pack_compact_e2ee_message(seq_id, to, chunks)
        raw = self.request.compact_request(COMPACT_E2EE_MESSAGE_ENDPOINT, seq_id, body)
        return decode_compact_message_response(raw)

    # ========== Events ==========

    def get_dispatcher(self):
        """Lazily create the PUSH event dispatcher (Phase 3 Step 10)."""
        dispatcher = getattr(self, "_dispatcher", None)
        if dispatcher is None:
            from .realtime.dispatcher import EventDispatcher

            dispatcher = EventDispatcher(self)
            self._dispatcher = dispatcher
        return dispatcher

    def watch_chats(self, *chat_mids: str) -> None:
        """Register Square chats for :meth:`listen` to fetch events from."""
        for mid in chat_mids:
            if mid not in self._watch_chat_mids:
                self._watch_chat_mids.append(mid)

    def listen(self, talk: bool = True, square: bool = True) -> None:
        """Start the PUSH stream and dispatch decrypted events.

        Talk operations are auto-decrypted and emitted as ``message`` events
        (``TalkMessage``); Square notifications as ``square:message``
        (``SquareMessage``). Register handlers via :meth:`on`, and the Square
        chats to watch via :meth:`watch_chats`.
        """
        from .realtime.push.data import ServiceType

        dispatcher = self.get_dispatcher()

        # Talk operations are routed straight into the dispatcher by
        # PushManager itself; Square events arrive through ``on_event`` and
        # are forwarded here so both paths fan out from the same dispatcher.
        def _on_event(service_type, event):
            if service_type == ServiceType.SQUARE:
                dispatcher.dispatch_square_event(event)
            else:
                dispatcher.dispatch_talk_operation(event)

        services = []
        if square:
            services.append(ServiceType.SQUARE)
        if talk:
            services.append(ServiceType.TALK_SYNC)
        if not services:
            raise ValueError("listen() requires talk and/or square to be enabled")

        return self.start_push(
            list(self._watch_chat_mids), on_event=_on_event, services=services
        )

    def on(self, event: str, callback: Optional[Callable] = None):
        """
        Register event callback.
        Can be used as a method or decorator.

        Args:
            event: Event name
            callback: Callback function (optional if used as decorator)
        """

        def decorator(func: Callable):
            if event not in self._callbacks:
                self._callbacks[event] = []
            self._callbacks[event].append(func)
            return func

        if callback:
            return decorator(callback)
        return decorator

    def emit(self, event: str, *args, **kwargs):
        """Emit event to callbacks"""
        for callback in self._callbacks.get(event, []):
            callback(*args, **kwargs)

    # ========== Utilities ==========

    def get_to_type(self, mid: str) -> Optional[int]:
        """Get target type from mid prefix"""
        return get_mid_type(mid)
