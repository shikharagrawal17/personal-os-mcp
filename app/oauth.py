import base64
import hashlib
import html
import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from urllib.parse import urlencode
from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel
from .config import settings
from .db import SessionLocal
from .models import OAuthClient, OAuthCode, OAuthToken
from .security import hash_token

router = APIRouter(tags=["oauth"])


def _base_url(request: Request) -> str:
    configured = settings.public_base_url.strip().rstrip("/")
    if configured and configured != "http://localhost:8000":
        return configured
    render_url = os.environ.get("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    if render_url:
        return render_url
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host", request.headers.get("host", "localhost:8000"))
    return f"{proto}://{host}".rstrip("/")


def _verify_pkce(verifier: str, challenge: Optional[str], method: Optional[str]) -> bool:
    if not challenge:
        return True
    if (method or "plain").upper() == "S256":
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        encoded = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        return secrets.compare_digest(encoded, challenge)
    return secrets.compare_digest(verifier, challenge)


class DynamicClientRegisterIn(BaseModel):
    client_name: str = "Gemini Custom App"
    redirect_uris: List[str]
    grant_types: Optional[List[str]] = None
    response_types: Optional[List[str]] = None
    token_endpoint_auth_method: Optional[str] = "none"


@router.get("/.well-known/oauth-protected-resource")
@router.get("/.well-known/oauth-protected-resource/mcp")
def protected_resource_metadata(request: Request):
    base = _base_url(request)
    return {
        "resource": f"{base}/mcp",
        "authorization_servers": [base],
        "scopes_supported": ["mcp"],
        "bearer_methods_supported": ["header"],
    }


@router.get("/.well-known/oauth-authorization-server")
def authorization_server_metadata(request: Request):
    base = _base_url(request)
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
        "scopes_supported": ["mcp"],
    }


@router.post("/oauth/register", status_code=201)
def register_client(payload: DynamicClientRegisterIn):
    if not payload.redirect_uris:
        raise HTTPException(400, "redirect_uris is required")
    client_id = f"pos_{secrets.token_urlsafe(16)}"
    with SessionLocal() as db:
        row = OAuthClient(
            client_id=client_id,
            client_secret=None,
            client_name=payload.client_name[:160],
            redirect_uris=json.dumps(payload.redirect_uris),
        )
        db.add(row)
        db.commit()
    return {
        "client_id": client_id,
        "client_name": payload.client_name,
        "redirect_uris": payload.redirect_uris,
        "grant_types": ["authorization_code"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }


def _render_consent_page(
    client_name: str,
    client_id: str,
    redirect_uri: str,
    state: str,
    code_challenge: str,
    code_challenge_method: str,
    scope: str,
    error: str = "",
) -> str:
    err_html = f'<p style="color:#991b1b;background:#fee2e2;padding:10px 14px;border-radius:10px;font-size:13px;">{html.escape(error)}</p>' if error else ""
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>Authorize PersonalOS MCP</title>
  <link rel="icon" href="/favicon.svg" type="image/svg+xml"/>
  <link rel="preconnect" href="https://fonts.googleapis.com"/>
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin/>
  <link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;700&family=Fragment+Mono&family=Libre+Baskerville:ital,wght@0,400;1,400&display=swap" rel="stylesheet"/>
  <style>
    body {{ font-family: "DM Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background:#f8f6f3; color:#2a3132; display:flex; align-items:center; justify-content:center; min-height:100vh; margin:0; padding:16px; }}
    .card {{ background:#ebe9e4; border-radius:20px; max-width:440px; width:100%; padding:32px; }}
    .mark {{ display:flex; align-items:center; gap:12px; font-family:"Libre Baskerville", Georgia, serif; color:#ff5900; font-size:21px; line-height:1.05; margin-bottom:18px; }}
    .mark span {{ font-style:italic; color:#001666; }}
    h1 {{ margin:0 0 10px; font-family:"Libre Baskerville", Georgia, serif; font-style:italic; font-weight:400; font-size:32px; line-height:1.2; letter-spacing:-0.02em; color:#001666; }}
    p {{ color:#5f6566; font-size:15px; line-height:1.45; margin:0 0 14px; }}
    label {{ display:block; font-size:12px; font-weight:700; text-transform:uppercase; letter-spacing:0.15em; color:#5f6566; margin-top:16px; margin-bottom:8px; }}
    input[type=password] {{ width:100%; box-sizing:border-box; padding:12px 14px; border-radius:10px; border:1px solid transparent; background:#f8f6f3; color:#2a3132; font-family:"Fragment Mono", monospace; font-size:14px; outline:none; }}
    input[type=password]:focus {{ border-color:#001666; }}
    button {{ width:100%; margin-top:18px; height:48px; padding:0 24px; border:none; border-radius:99px; background:#ff5900; color:#f8f6f3; font-family:"DM Sans", sans-serif; font-weight:500; font-size:16px; cursor:pointer; }}
    button:hover {{ background:#e55000; }}
    .scope {{ display:inline-block; background:#d5e3fc; color:#001666; border-radius:99px; padding:6px 14px; font-size:13px; font-weight:500; font-family:"Fragment Mono", monospace; margin:4px 0 8px; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="mark"><svg width="36" height="36" viewBox="0 0 64 64" fill="none" style="border-radius:10px;flex-shrink:0"><rect width="64" height="64" rx="16" fill="#252A2C"/><ellipse cx="32" cy="34" rx="22" ry="12.5" transform="rotate(-24 32 34)" stroke="#CADCFC" stroke-opacity="0.45" stroke-width="1.8"/><path d="M14 45.5L27.5 23.5L34.5 33L40.5 25.5L50 45.5" stroke="#FF5900" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/><path d="M40.5 21.5C34.5 17.5 23 18.8 22 25.8C21 32.8 42.5 31.8 42.5 39.8C42.5 47.2 28 48.8 21 43.2" stroke="#F8F6F3" stroke-width="4.8" stroke-linecap="round"/><path d="M32 9.5L33.9 14.6L39 16.5L33.9 18.4L32 23.5L30.1 18.4L25 16.5L30.1 14.6L32 9.5Z" fill="#FF5900"/></svg><div>Shikhar<span>OS</span></div></div>
    <h1>Connect {html.escape(client_name)}</h1>
    <p>Authorize access to your <strong>PersonalOS</strong> MCP connector (39 unified tools across Money, Tasks, Brain, Career, CRM, WhatsApp &amp; Health).</p>
    <div class="scope">scope: {html.escape(scope)}</div>
    {err_html}
    <form method="post" action="/oauth/authorize">
      <input type="hidden" name="client_id" value="{html.escape(client_id)}"/>
      <input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}"/>
      <input type="hidden" name="state" value="{html.escape(state)}"/>
      <input type="hidden" name="code_challenge" value="{html.escape(code_challenge)}"/>
      <input type="hidden" name="code_challenge_method" value="{html.escape(code_challenge_method)}"/>
      <input type="hidden" name="scope" value="{html.escape(scope)}"/>
      <label for="passcode">Owner Passcode</label>
      <input id="passcode" name="passcode" type="password" required autocomplete="current-password" placeholder="Enter OAUTH_ADMIN_PASSCODE"/>
      <button type="submit">Approve &amp; Connect ↗</button>
    </form>
  </div>
</body>
</html>"""


@router.get("/oauth/authorize", response_class=HTMLResponse)
def authorize_get(
    client_id: str = Query(...),
    redirect_uri: str = Query(...),
    response_type: str = Query("code"),
    state: str = Query(""),
    code_challenge: str = Query(""),
    code_challenge_method: str = Query("S256"),
    scope: str = Query("mcp"),
):
    if response_type != "code":
        raise HTTPException(400, "Unsupported response_type")
    with SessionLocal() as db:
        client = db.get(OAuthClient, client_id)
        if not client:
            raise HTTPException(400, "Unknown client_id")
        uris = json.loads(client.redirect_uris)
        if redirect_uri not in uris:
            raise HTTPException(400, "Invalid redirect_uri")
        name = client.client_name
    return HTMLResponse(
        _render_consent_page(name, client_id, redirect_uri, state, code_challenge, code_challenge_method, scope)
    )


@router.post("/oauth/authorize")
def authorize_post(
    client_id: str = Form(...),
    redirect_uri: str = Form(...),
    state: str = Form(""),
    code_challenge: str = Form(""),
    code_challenge_method: str = Form("S256"),
    scope: str = Form("mcp"),
    passcode: str = Form(...),
):
    with SessionLocal() as db:
        client = db.get(OAuthClient, client_id)
        if not client or redirect_uri not in json.loads(client.redirect_uris):
            raise HTTPException(400, "Invalid client_id or redirect_uri")
        if not secrets.compare_digest(passcode.strip(), settings.oauth_admin_passcode):
            return HTMLResponse(
                _render_consent_page(
                    client.client_name, client_id, redirect_uri, state, code_challenge, code_challenge_method, scope,
                    error="Incorrect passcode.",
                ),
                status_code=403,
            )
        code = secrets.token_urlsafe(32)
        db.add(
            OAuthCode(
                code=code,
                client_id=client_id,
                redirect_uri=redirect_uri,
                code_challenge=code_challenge or None,
                code_challenge_method=code_challenge_method or None,
                scope=scope or "mcp",
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            )
        )
        db.commit()
    params = {"code": code}
    if state:
        params["state"] = state
    sep = "&" if "?" in redirect_uri else "?"
    return RedirectResponse(url=f"{redirect_uri}{sep}{urlencode(params)}", status_code=302)


@router.post("/oauth/token")
async def token_endpoint(request: Request):
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        data = await request.json()
    else:
        form = await request.form()
        data = dict(form)

    grant_type = data.get("grant_type")
    if grant_type != "authorization_code":
        return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)

    code = str(data.get("code", ""))
    client_id = str(data.get("client_id", ""))
    redirect_uri = str(data.get("redirect_uri", ""))
    code_verifier = str(data.get("code_verifier", ""))

    with SessionLocal() as db:
        row = db.get(OAuthCode, code)
        if not row or row.client_id != client_id or row.redirect_uri != redirect_uri:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
        if expires <= datetime.now(timezone.utc):
            db.delete(row)
            db.commit()
            return JSONResponse({"error": "invalid_grant", "error_description": "Code expired"}, status_code=400)
        if row.code_challenge and not _verify_pkce(code_verifier, row.code_challenge, row.code_challenge_method):
            return JSONResponse({"error": "invalid_grant", "error_description": "PKCE check failed"}, status_code=400)

        access_token = secrets.token_urlsafe(40)
        db.add(
            OAuthToken(
                token_hash=hash_token(access_token),
                client_id=client_id,
                scope=row.scope,
                expires_at=datetime.now(timezone.utc) + timedelta(seconds=settings.oauth_token_ttl_seconds),
            )
        )
        scope = row.scope
        db.delete(row)
        db.commit()

    return {
        "access_token": access_token,
        "token_type": "Bearer",
        "expires_in": settings.oauth_token_ttl_seconds,
        "scope": scope,
    }
