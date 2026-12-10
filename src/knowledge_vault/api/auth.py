from collections.abc import Awaitable, Callable

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from knowledge_vault.auth.cloudflare import current_cloudflare_principal
from knowledge_vault.auth.tokens import Principal, Scope
from knowledge_vault.services.errors import ForbiddenError, UnauthorizedError

_bearer = HTTPBearer(auto_error=False)


async def _record_authenticated(request: Request, principal: Principal) -> None:
    # Dedicated inspection credentials remain confined to a read-only data path.
    if request.url.path.startswith("/api/v1/read/"):
        return
    request.scope.setdefault("state", {})["analytics_principal"] = principal.id
    await request.app.state.container.analytics.record_security("authenticated")


async def authenticated(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> Principal:
    cloudflare_principal = current_cloudflare_principal()
    if cloudflare_principal is not None:
        await _record_authenticated(request, cloudflare_principal)
        return cloudflare_principal
    if credentials is None or credentials.scheme.casefold() != "bearer":
        await request.app.state.container.analytics.record_security("missing_credentials")
        raise UnauthorizedError("bearer authentication is required")
    principal = request.app.state.container.authenticator.authenticate(credentials.credentials)
    if principal is None:
        await request.app.state.container.analytics.record_security("invalid_credentials")
        raise UnauthorizedError("bearer token is invalid")
    await _record_authenticated(request, principal)
    return principal


def require_scope(scope: Scope) -> Callable[..., Awaitable[Principal]]:
    async def dependency(
        request: Request, principal: Principal = Depends(authenticated)
    ) -> Principal:
        if not principal.permits(scope):
            raise ForbiddenError(f"missing required scope: {scope}")
        request.app.state.container.rate_limits.enforce(principal.id, scope)
        return principal

    return dependency
