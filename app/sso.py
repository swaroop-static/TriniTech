"""Real university SSO (OIDC), inactive until the university issues credentials.

This cannot be tested end-to-end in this build because Northeastern hasn't
issued an OIDC client id/secret yet -- that's not a code gap, it's a
credentials gap. What's built instead is the real integration path, wired to
a real OIDC library (Authlib) rather than a hand-rolled token exchange, so
that when credentials exist the only step left is filling in three env vars
(see .env.example: OIDC_ISSUER, OIDC_CLIENT_ID, OIDC_CLIENT_SECRET) -- no
further code change should be required.

Until then, `is_configured()` is False and `/student/login`'s mock picker
(clearly labeled as a demo stand-in) is the only way in, same as before.
"""
import os

from authlib.integrations.starlette_client import OAuth

oauth = OAuth()


def is_configured() -> bool:
    return bool(
        os.environ.get("OIDC_ISSUER")
        and os.environ.get("OIDC_CLIENT_ID")
        and os.environ.get("OIDC_CLIENT_SECRET")
    )


if is_configured():
    oauth.register(
        name="university",
        server_metadata_url=f"{os.environ['OIDC_ISSUER'].rstrip('/')}/.well-known/openid-configuration",
        client_id=os.environ["OIDC_CLIENT_ID"],
        client_secret=os.environ["OIDC_CLIENT_SECRET"],
        client_kwargs={"scope": os.environ.get("OIDC_SCOPE", "openid email profile")},
    )
