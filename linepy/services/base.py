# -*- coding: utf-8 -*-
"""Base Service module for LINEPY."""

import time
from typing import Any, List, Optional, Type, TypeVar, Union

from ..exceptions import LineException
from ..models.base import ModelBase
from ..models.base import validate_python as _validate_python

T = TypeVar("T", bound=ModelBase)

# LINE 側が輻輳/レート制限で「もう一度」と言っている時のヒント文言。
# サーバのエラー struct によって message/metadata どちらに乗るか一定しない
# ("[400] None" で message が null、実際の文言は metadata 側、という
# ケースを実機で確認済み) ので、_call() では両方を見て判定する。
_RETRY_AFTER_HINT = "しばらくしてから"


def _convert_int_keys_to_str(data: Any) -> Any:
    """
    Recursively convert integer keys in a dict to string keys.

    This is needed because Thrift responses use integer field IDs as keys,
    but Pydantic's Field(alias=...) expects string keys.
    """
    if isinstance(data, dict):
        return {str(k): _convert_int_keys_to_str(v) for k, v in data.items()}
    elif isinstance(data, list):
        return [_convert_int_keys_to_str(item) for item in data]
    else:
        return data


def validate_response_model(data: Any, response_model: Any) -> Any:
    """Validate thrift-decoded ``data`` against ``response_model``.

    ``response_model`` may be a plain :class:`~linepy.models.base.ModelBase`
    dataclass *or* a typing generic such as ``List[SomeModel]`` /
    ``Dict[str, Model]`` -- ``linepy.models.base.validate_python`` (the
    ``TypeAdapter.validate_python`` equivalent) handles both shapes
    uniformly, structurally recursing into ``List``/``Dict``/dataclass as
    needed (used by ~40 methods such as ``getE2EEPublicKeys``, which returns
    ``List[Pb1_C13097n4]``).

    Int-keyed thrift field dicts are recursively normalized to string keys
    (matching each model's ``model_field(alias="<id>")``) regardless of
    whether ``data`` itself is a dict, a list of dicts, or a bare scalar --
    converting only when the *top-level* value is a dict would silently
    leave a ``List[...]`` response's items (which carry the actual
    int-keyed dicts) unconverted.
    """
    data = _convert_int_keys_to_str(data)
    return _validate_python(response_model, data)


class ServiceBase:
    """Base class for all services."""

    ENDPOINT: str = ""
    PROTOCOL: int = 4

    def __init__(self, client):
        self.client = client

    def _call(
        self,
        method: str,
        params: Optional[List] = None,
        response_model: Optional[Type[T]] = None,
        endpoint: Optional[str] = None,
        retries: int = 4,
        backoff: float = 0.5,
        idempotent: bool = True,
    ) -> Any:
        """Make an API call.

        複数チャットの同時ポーリング等でリクエストが重なると、LINE側の
        輻輳/レート制限とみられる一時的なエラー (接続断などの OSError,
        "しばらくしてからもう一度お試しください" 文言付きの 400) が
        発生することがある。全サービス共通のこの一箇所でリトライすることで、
        個々の呼び出し元 (sendMessage, fetchSquareChatEvents, ...) が
        いちいち意識しなくても自動的に回復するようにする。
        それ以外の LineException (404/403 等、意味のあるエラー) は
        リトライせず即座に伝播させる。

        OSError/httpx.TransportError はリクエストがサーバに届いたかどうか
        分からない (レスポンスだけ失われた可能性がある) ため、sendMessage
        のような非冪等な呼び出しで無条件にリトライすると、サーバ側では
        成功していたのに同じ内容をもう一度送ってしまい、二重送信になり得る。
        ``idempotent=False`` を指定した呼び出しではこのケースをリトライせず
        即座に例外を伝播させる (400 の "しばらくしてから" はサーバが
        明示的に未処理だと言っているので、idempotent の値に関わらず
        引き続きリトライする)。
        """
        import httpx

        from ..protocol.thrift import write_thrift

        if params is None:
            params = []

        target_endpoint = endpoint if endpoint is not None else self.ENDPOINT

        data = write_thrift(params, method, self.PROTOCOL)

        last_exc: BaseException
        for attempt in range(retries + 1):
            try:
                response = self.client.request.request(
                    path=target_endpoint,
                    data=data,
                    protocol=self.PROTOCOL,
                )
            except httpx.HTTPStatusError as e:
                # HTTP error (4xx, 5xx)
                # Try to parse response body for more info
                body = ""
                try:
                    body = e.response.text[:500]  # First 500 chars
                except Exception:
                    pass

                last_exc = LineException(
                    code=e.response.status_code,
                    message=f"HTTP {e.response.status_code}: {e.response.reason_phrase}",
                    metadata={"body": body, "url": str(e.request.url)},
                )
            except (OSError, httpx.TransportError) as e:
                # EAGAIN やコネクション断など、輻輳時によく出る一時的なもの。
                # サーバに届いたかどうか不明なため、非冪等な呼び出しでは
                # リトライしない (下の should_retry 判定で idempotent を見る)。
                last_exc = e
            else:
                # Check for Thrift-level error
                if isinstance(response, dict) and "error" in response:
                    err = response["error"]
                    last_exc = LineException(
                        code=err.get("code", -1),
                        message=err.get("message", "Unknown error"),
                        metadata=err.get("metadata"),
                    )
                else:
                    return self._validate_response(response, response_model)

            if isinstance(last_exc, LineException):
                # ヒント文言は message/metadata どちらに乗るか一定しない
                # ("[400] None" で message が null、実際の文言は metadata
                # 側、というケースを実機で確認済み) ので両方見る。
                haystack = f"{last_exc.message or ''} {last_exc.metadata or ''}"
                should_retry = last_exc.code == 400 and _RETRY_AFTER_HINT in haystack
            else:
                # OSError/httpx.TransportError: サーバに届いたか不明なので
                # 非冪等な呼び出しではリトライしない。
                should_retry = idempotent

            if not should_retry or attempt >= retries:
                raise last_exc

            time.sleep(backoff * (attempt + 1))

        raise last_exc  # pragma: no cover -- ループは必ず return/raise で抜ける

    def _validate_response(
        self, data: Any, response_model: Optional[Type[T]] = None
    ) -> Union[T, Any]:
        """Validate and parse response data into a Pydantic model (or a
        generic such as ``List[Model]``/``Dict[str, Model]``)."""
        if response_model and data is not None:
            return validate_response_model(data, response_model)

        return data
