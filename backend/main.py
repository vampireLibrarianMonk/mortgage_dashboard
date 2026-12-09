from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import profiles_store
from calculations import calculate
from console_routes import router as console_router
from models import CalculateRequest, CalculateResponse
from plaid_routes import router as plaid_router
from subscription_routes import router as subscription_router
from tax.routes import router as tax_router

app = FastAPI(title="Mortgage Dashboard API")

# CORS is only needed for local dev, where the Vite dev server (5173) calls the
# API on a different origin. In production the app is same-origin (FastAPI serves
# the built frontend), so these origins are harmless but unused.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost:5174"],
    allow_methods=["*"],
    allow_headers=["*"],
)


app.include_router(plaid_router)
app.include_router(console_router)
app.include_router(tax_router)
app.include_router(subscription_router)


@app.post("/calculate", response_model=CalculateResponse)
def calculate_endpoint(req: CalculateRequest):
    return calculate(req)


# --- Profile management ---

class SaveProfileRequest(BaseModel):
    address: str
    data: dict


@app.get("/profiles")
def list_profiles_endpoint():
    return profiles_store.list_profiles()


@app.post("/profiles")
def save_profile_endpoint(req: SaveProfileRequest):
    return profiles_store.save_profile(req.address, req.data)


@app.get("/profiles/{profile_id}")
def load_profile_endpoint(profile_id: str):
    result = profiles_store.load_profile(profile_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    return result


@app.delete("/profiles/{profile_id}")
def delete_profile_endpoint(profile_id: str):
    if not profiles_store.delete_profile(profile_id):
        raise HTTPException(status_code=404, detail="Profile not found")
    return {"ok": True}


@app.get("/healthz")
def healthz():
    """Liveness probe used by the reverse proxy / startup checks."""
    return {"status": "ok"}


# --- System refresh (manual, replaces the recurring health-check pop-ups) ---
# The health check runs once at logon; instead of polling every few minutes (a
# PowerShell window kept flashing), the app exposes a manual "Refresh services"
# action. It runs deploy/health-check.ps1, which relaunches the proxy / sibling
# app if they are down, and returns the check's output for the UI to display.

@app.post("/system/refresh")
def system_refresh():
    """Run the deploy health check once, on demand, and return its output lines.

    Best-effort: if the script or PowerShell isn't available (e.g. non-Windows dev
    box), report that cleanly rather than erroring.
    """
    import subprocess  # nosec B404 - fixed local deploy script, no shell, no user input
    from pathlib import Path

    script = Path(__file__).resolve().parent.parent / "deploy" / "health-check.ps1"
    if not script.is_file():
        return {"ok": False, "output": [f"health-check.ps1 not found at {script}"]}
    try:
        # Launches a fixed, in-repo PowerShell script with a constant argument
        # list (no shell, no user-controlled input).
        proc = subprocess.run(  # noqa: S603  # nosec B603 B607
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",  # noqa: S607
             "-File", str(script)],
            capture_output=True, text=True, timeout=60,
        )
        lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
        if proc.stderr and proc.stderr.strip():
            lines += ["stderr: " + ln for ln in proc.stderr.splitlines() if ln.strip()]
        return {"ok": proc.returncode == 0, "output": lines or ["health check ran (no output)"]}
    except FileNotFoundError:
        return {"ok": False, "output": ["powershell.exe not available on this host"]}
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": ["health check timed out after 60s"]}
    except Exception as e:  # noqa: BLE001 - surface any launch failure to the UI
        return {"ok": False, "output": [f"failed to run health check: {e}"]}


# --- Static frontend (production) ---
# When the frontend has been built (`npm run build`), FastAPI serves the compiled
# SPA from frontend/dist so the whole app runs on a single port behind the proxy.
# In dev this directory won't exist and the Vite dev server handles the UI instead.
_DIST_DIR = (Path(__file__).resolve().parent.parent / "frontend" / "dist")

if _DIST_DIR.is_dir():
    _DIST_ROOT = _DIST_DIR.resolve()
    _INDEX_HTML = _DIST_ROOT / "index.html"
    _ASSETS_DIR = _DIST_DIR / "assets"
    if _ASSETS_DIR.is_dir():
        app.mount("/assets", StaticFiles(directory=_ASSETS_DIR), name="assets")

    @app.get("/")
    def _serve_index():
        return FileResponse(_INDEX_HTML)

    @app.get("/{full_path:path}")
    def _serve_spa(full_path: str):
        """Serve a real static file if it exists inside dist, else fall back to
        index.html (SPA client-side routing).

        Security: the candidate path is resolved and confirmed to live INSIDE the
        dist directory before serving. Without this, a crafted request such as
        `GET /..%2F..%2F.env` (whose double-encoded traversal slips past the
        router's normalization) would resolve outside dist and disclose arbitrary
        readable files (e.g. the .env with Plaid secrets). Any path that escapes
        dist falls through to index.html.
        """
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Unknown API endpoint")
        candidate = (_DIST_ROOT / full_path).resolve()
        if candidate.is_file() and candidate.is_relative_to(_DIST_ROOT):
            return FileResponse(candidate)
        return FileResponse(_INDEX_HTML)
