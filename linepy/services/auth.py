from ..models.generated import RefreshAccessTokenResponse
from .base import ServiceBase


class AuthService(ServiceBase):
    """Auth Service for token management (synced with linejs base/service/auth/mod.ts)."""

    ENDPOINT = "/AS4"
    TOKEN_REFRESH_ENDPOINT = "/EXT/auth/tokenrefresh/v1"
    LOGOUT_ENDPOINT = "/RS4"
    PROTOCOL = 4  # TCompactProtocol

    def refresh(
        self,
        refresh_token: str
    ) -> RefreshAccessTokenResponse:
        """
        Refresh access token using refresh token.

        Args:
            refresh_token: The refresh token string

        Returns:
            RefreshAccessTokenResponse containing new access token
        """
        METHOD_NAME = "refresh"

        # Build request struct: [[12, 1, [[11, 1, refresh_token]]]]
        # Struct ID 12, Field ID 1: RefreshAccessTokenRequest
        # RefreshAccessTokenRequest Field ID 1: refresh_token (String)
        params = [
            [12, 1, [
                [11, 1, refresh_token]
            ]]
        ]

        return self._call(
            METHOD_NAME,
            params,
            response_model=RefreshAccessTokenResponse,
            endpoint=self.TOKEN_REFRESH_ENDPOINT,
        )

    def reportRefreshedAccessToken(
        self,
        access_token: str
    ) -> None:
        """
        Report that access token was refreshed (sent to /AS4, matching linejs).
        """
        METHOD_NAME = "reportRefreshedAccessToken"

        # ReportRefreshedAccessTokenRequest
        # Field 1: access_token
        params = [
            [12, 1, [
                [11, 1, access_token]
            ]]
        ]

        return self._call(
            METHOD_NAME,
            params,
            endpoint=self.ENDPOINT,
        )

    def logout_z(self) -> bool:
        """
        Server-side logout via ``logoutZ`` on ``/RS4`` (port of linejs ``AuthService.logoutZ``).
        """
        # Compact Thrift call for logoutZ() with zero args:
        # 0x82 0x21 0x00 0x07 "logoutZ" 0x00
        payload = bytes([
            0x82, 0x21, 0x00, 0x07, 0x6C, 0x6F, 0x67, 0x6F, 0x75, 0x74, 0x5A, 0x00,
        ])
        response = self.client.request.request(
            path=self.LOGOUT_ENDPOINT,
            data=payload,
            protocol=self.PROTOCOL,
        )
        if isinstance(response, dict) and "error" in response:
            err = response["error"]
            from ..exceptions import LineException

            raise LineException(
                code=err.get("code", -1),
                message=err.get("message", "logoutZ failed"),
                metadata=err.get("metadata"),
            )
        return True if response is None else bool(response)
