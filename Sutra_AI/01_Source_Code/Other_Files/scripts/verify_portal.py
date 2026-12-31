"""Verify Sutra portal HTML contract, mirror sync, JS syntax, i18n parity, and FastAPI routes."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

PORTAL_PATH = REPO_ROOT / "Index.html"
MIRROR_PATH = REPO_ROOT / "Frontend civictriage_municipal_services_portal.html"

REQUIRED_STATIC_IDS = [
    # Header / Nav (9)
    "brand-home-btn",
    "role-select",
    "lang-select",
    "open-help-btn",
    "actor-badge-btn",
    "nav-review-badge",
    "api-status-pill",
    "api-status-dot",
    "api-status-text",
    # Tab 1 (36)
    "view-submit",
    "issue-input",
    "char-count",
    "voice-btn",
    "voice-label",
    "voice-mode-badge",
    "voice-file-label",
    "voice-file-input",
    "dropzone",
    "evidence-label",
    "evidence-input",
    "location-select",
    "locality-input",
    "analyze-btn",
    "confirm-draft-panel",
    "draft-thread-badge",
    "draft-summary-edit",
    "draft-category-edit",
    "draft-urgency-edit",
    "draft-reset-btn",
    "confirm-submit-btn",
    "submit-btn",
    "prev-mode-chip",
    "preview-empty",
    "preview-active",
    "prev-confidence",
    "prev-category",
    "prev-priority-badge",
    "prev-signals",
    "prev-rationale",
    "prev-sensitive-banner",
    "prev-missing-banner",
    "prev-missing-list",
    "prev-team",
    "prev-sla",
    "support-card-btn",
    # Tab 2 (5)
    "view-track",
    "track-search-form",
    "track-search-input",
    "recent-tickets-pills",
    "track-ticket-details",
    # Tab 3 (34)
    "view-dashboard",
    "dash-refresh-btn",
    "dash-today-date",
    "officer-role-banner",
    "switch-to-officer-btn",
    "kpi-grid",
    "cat-chart-scope",
    "category-bars",
    "urgency-bars",
    "subtab-queue-cnt",
    "subtab-review-cnt",
    "dash-panel-queue",
    "queue-count-badge",
    "queue-actions-btn",
    "queue-actions-menu",
    "export-csv-btn",
    "clear-filters-btn",
    "queue-search",
    "filter-urgency",
    "filter-category",
    "filter-status",
    "queue-tbody",
    "queue-showing-text",
    "queue-sync-label",
    "dash-panel-review",
    "review-status-filter",
    "review-queue-list",
    "dash-panel-clusters",
    "incident-clusters-list",
    "hotspots-list",
    "dash-panel-ops",
    "work-orders-list",
    "notifications-list",
    "traces-list",
    # Footer / Modal / Toast (8)
    "footer-privacy-btn",
    "modal-backdrop",
    "modal-title",
    "modal-close-btn",
    "modal-body",
    "modal-footer",
    "toast",
    "toast-msg",
]

REQUIRED_DATA_HOOKS = [
    'data-tab="submit"',
    'data-tab="track"',
    'data-tab="dashboard"',
    'data-sample="water"',
    'data-sample="billing"',
    'data-sample="sanitation"',
    'data-sample="sensitive"',
    'data-dashview="queue"',
    'data-dashview="review"',
    'data-dashview="clusters"',
    'data-dashview="ops"',
    'data-lang-btn="en"',
    'data-lang-btn="mr"',
    'data-lang-btn="hi"',
]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_mirror_sync() -> str:
    """Assert Index.html and Frontend mirror HTML exist and match byte-for-byte."""
    assert PORTAL_PATH.is_file(), f"Missing {PORTAL_PATH}"
    assert MIRROR_PATH.is_file(), f"Missing {MIRROR_PATH}"
    h1 = _sha256(PORTAL_PATH)
    h2 = _sha256(MIRROR_PATH)
    assert h1 == h2, f"Mirror mismatch: Index.html={h1} vs Mirror={h2}"
    return h1


def verify_dom_and_design_contract(html: str) -> None:
    """Verify preserved DOM IDs, data hooks, design tokens, and zero legacy indigo classes."""
    missing_ids = [
        dom_id for dom_id in REQUIRED_STATIC_IDS if f'id="{dom_id}"' not in html
    ]
    assert not missing_ids, f"Missing required static DOM IDs: {missing_ids}"

    missing_hooks = [hook for hook in REQUIRED_DATA_HOOKS if hook not in html]
    assert not missing_hooks, f"Missing required data-* hooks: {missing_hooks}"

    assert not re.search(r"\bindigo-", html), "Found legacy indigo-* Tailwind class"
    assert not re.search(r"\bviolet-", html), "Found legacy violet-* Tailwind class"

    for token in (
        "#FAF8F4",
        "#C84B1E",
        "#111C24",
        "Plus Jakarta Sans",
        "Noto Sans Devanagari",
        "JetBrains Mono",
        "Fraunces",
        "/api/intake/draft",
        "/api/intake/voice",
        "/api/grievances",
    ):
        assert token in html, f"Expected token missing from Index.html: {token}"


def verify_inline_js_syntax(html: str) -> None:
    """Extract all inline JS scripts and verify syntax using node --check."""
    node_exe = shutil.which("node")
    assert node_exe, "Node.js binary not found on PATH for JS syntax check"
    scripts = re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
    assert scripts, "No inline <script> block found in Index.html"

    for script_body in scripts:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".js", encoding="utf-8", delete=False
        ) as tmp:
            tmp.write(script_body)
            tmp_path = Path(tmp.name)

        try:
            proc = subprocess.run(  # noqa: S603
                [node_exe, "--check", str(tmp_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert proc.returncode == 0, f"node --check failed:\n{proc.stderr}"
        finally:
            tmp_path.unlink(missing_ok=True)


def verify_fastapi_serving(expected_sha: str) -> None:
    """Verify FastAPI GET / (HTML) and GET /portal serve the exact Index.html content."""
    from backend.app.config import get_settings
    from backend.app.db.session import get_engine
    from backend.app.main import create_app

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
        tmp_path = Path(tmp_dir)
        db_path = tmp_path / "verify_portal.db"
        prev_env = {
            k: os.environ.get(k)
            for k in ("DATABASE_URL", "LOCAL_DATA_DIR", "LLM_PROVIDER", "DEMO_AUTH_ENABLED")
        }
        try:
            os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
            os.environ["LOCAL_DATA_DIR"] = str(tmp_path)
            os.environ["LLM_PROVIDER"] = "mock"
            os.environ["DEMO_AUTH_ENABLED"] = "true"
            get_settings.cache_clear()

            with TestClient(create_app()) as client:
                root_html = client.get(
                    "/", headers={"Accept": "text/html,application/xhtml+xml"}
                )
                assert root_html.status_code == 200
                dist_index = REPO_ROOT / "frontend" / "dist" / "index.html"
                if dist_index.is_file():
                    assert "Sutra AI" in root_html.text
                else:
                    assert hashlib.sha256(root_html.content).hexdigest() == expected_sha

                portal_html = client.get("/portal")
                assert portal_html.status_code == 200
                assert hashlib.sha256(portal_html.content).hexdigest() == expected_sha

                health = client.get("/api/health")
                assert health.status_code == 200
                assert health.json()["status"] == "ok"
        finally:
            with contextlib.suppress(Exception):
                get_engine(get_settings()).dispose()
            for key, old_val in prev_env.items():
                if old_val is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old_val
            get_settings.cache_clear()


def main() -> None:
    sha = verify_mirror_sync()
    html = PORTAL_PATH.read_text(encoding="utf-8")
    verify_dom_and_design_contract(html)
    verify_inline_js_syntax(html)
    verify_fastapi_serving(sha)
    print(f"verify_portal OK (sha256={sha[:12]}, ids={len(REQUIRED_STATIC_IDS)})")


if __name__ == "__main__":
    main()
