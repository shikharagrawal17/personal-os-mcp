from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, Response
from .api import router as api_router
from .config import is_public_deployment, settings
from .db import init_db
from .mcp_server import McpAuthMiddleware, mcp
from .oauth import router as oauth_router

STATIC_INDEX = Path(__file__).parent / "static" / "index.html"
STATIC_LOGO = Path(__file__).parent / "static" / "logo.png"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    insecure = settings.insecure_defaults()
    if insecure and is_public_deployment():
        raise RuntimeError(f"Refusing to start on a public URL with default secrets: {', '.join(insecure)}")
    init_db()
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="PersonalOS Unified Gateway", version="0.2.0", lifespan=lifespan)
app.include_router(api_router)
app.include_router(oauth_router)
app.add_middleware(McpAuthMiddleware)


@app.get("/logo.png", include_in_schema=False)
def logo_png():
    if STATIC_LOGO.exists():
        return Response(content=STATIC_LOGO.read_bytes(), media_type="image/png")
    return Response(status_code=204)


@app.get("/favicon.svg", include_in_schema=False)
@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return logo_png()


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def dashboard():
    if STATIC_INDEX.exists():
        return HTMLResponse(STATIC_INDEX.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>PersonalOS Unified Gateway</h1><p>MCP endpoint at <code>/mcp</code>.</p>")


# Mount FastMCP StreamableHTTP app at "/" so its internal "/mcp" route stays at "/mcp"
app.mount("/", mcp.streamable_http_app())


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=settings.host, port=settings.port)
