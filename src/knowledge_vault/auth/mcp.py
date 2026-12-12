from mcp.server.auth.provider import AccessToken

from knowledge_vault.auth.cloudflare import current_cloudflare_principal
from knowledge_vault.auth.tokens import TokenAuthenticator
from knowledge_vault.services.analytics import AnalyticsService


class MCPTokenVerifier:
    def __init__(
        self,
        authenticator: TokenAuthenticator,
        inspection_principals: frozenset[str] = frozenset(),
        analytics: AnalyticsService | None = None,
    ) -> None:
        self._authenticator = authenticator
        self._inspection_principals = inspection_principals
        self._analytics = analytics

    async def verify_token(self, token: str) -> AccessToken | None:
        bearer = self._authenticator.authenticate(token)
        if bearer is not None and bearer.id in self._inspection_principals:
            return None
        principal = current_cloudflare_principal() or bearer
        if principal is None:
            if self._analytics is not None:
                await self._analytics.record_security("invalid_credentials")
            return None
        if principal.id in self._inspection_principals:
            return None
        if self._analytics is not None:
            await self._analytics.record_security("authenticated")
        return AccessToken(
            token="[verified]",  # noqa: S106  # nosec B106
            client_id=principal.id,
            subject=principal.id,
            scopes=sorted(principal.scopes),
        )
