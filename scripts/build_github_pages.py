"""Build standalone 100% static VeloPass Prototype 2 website into `docs/` for GitHub Pages (github.io)."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from flask import Flask  # noqa: E402

FRONTEND_DIR = PROJECT_ROOT / "frontend"
TEMPLATES_DIR = FRONTEND_DIR / "templates"
STATIC_SRC_DIR = FRONTEND_DIR / "static"
DOCS_DIR = PROJECT_ROOT / "docs"
ASSET_VER = "2.13"


QUICK_LOGIN_HTML = """
      <div style="margin-top:16px;padding-top:14px;border-top:1px dashed #CBD5E1;">
        <div style="font-size:0.78rem;font-weight:800;color:#0F766E;text-transform:uppercase;letter-spacing:0.04em;margin-bottom:8px;">
          Đăng nhập nhanh 1 chạm (Bản Web Tĩnh GitHub.io)
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
          <button type="button" class="vp-btn vp-btn--outline vp-btn--sm" data-demo-login="nguyenvana|UserPass@123">
            User Phổ Thông (100k)
          </button>
          <button type="button" class="vp-btn vp-btn--outline vp-btn--sm" data-demo-login="sinhvien|UserPass@123">
            User HSSV (Vé Tháng)
          </button>
          <button type="button" class="vp-btn vp-btn--outline vp-btn--sm" data-demo-login="nhanvien|UserPass@123">
            User STAFF (Ưu tiên)
          </button>
          <button type="button" class="vp-btn vp-btn--accent vp-btn--sm" data-demo-login="admin|Admin@123456">
            Admin &amp; Máy Quét QR
          </button>
        </div>
      </div>
"""

QUICK_LOGIN_JS = """
      document.querySelectorAll("[data-demo-login]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const [idVal, pwVal] = btn.dataset.demoLogin.split("|");
          document.getElementById("login-id").value = idVal;
          document.getElementById("login-pw").value = pwVal;
          switchTab("login");
          formLogin.requestSubmit();
        });
      });
"""


def render_jinja_template(template_name: str, **context) -> str:
    app = Flask(__name__, template_folder=str(TEMPLATES_DIR))
    with app.app_context():
        tmpl = app.jinja_env.get_template(template_name)
        return tmpl.render(**context)


def rewrite_html_for_static(html: str, rel_prefix: str) -> str:
    # Rewrite root-relative static & manifest paths
    out = html.replace('href="/static/', f'href="{rel_prefix}static/')
    out = out.replace('src="/static/', f'src="{rel_prefix}static/')
    out = out.replace('href="/manifest.json"', f'href="{rel_prefix}manifest.json"')
    out = out.replace('href="/app"', f'href="{rel_prefix}app/"')

    # Inject static site flag + QR encoder + serverless backend right before api.js
    inject_scripts = (
        f'  <script>window.__VP_STATIC_SITE__ = true;</script>\n'
        f'  <script src="{rel_prefix}static/vendor/qrcode_svg.js?v={ASSET_VER}"></script>\n'
        f'  <script src="{rel_prefix}static/js/static_backend.js?v={ASSET_VER}"></script>\n'
        f'  <script src="{rel_prefix}static/js/api.js'
    )
    out = out.replace(f'  <script src="{rel_prefix}static/js/api.js', inject_scripts, 1)

    # Bump cache query string to latest static version
    for old_v in ("?v=2.6", "?v=2.9", "?v=2.10", "?v=2.11", "?v=2.12"):
        out = out.replace(old_v, f"?v={ASSET_VER}")

    return out


def build() -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)

    # Clean previously generated static folders/files while keeping markdown docs (e.g. HTTPS_DOMAIN_SETUP.md)
    for sub in ("static", "app", "admin", "login", "register"):
        target = DOCS_DIR / sub
        if target.exists():
            shutil.rmtree(target)

    # 1. Copy static assets
    shutil.copytree(STATIC_SRC_DIR, DOCS_DIR / "static")

    # Patch copied JS files for GitHub Pages subpath navigation & SW registration
    for js_name in ("api.js", "user_app.js", "admin_app.js"):
        js_path = DOCS_DIR / "static" / "js" / js_name
        txt = js_path.read_text(encoding="utf-8")
        txt = txt.replace(
            'window.location.href = "/login";',
            'window.location.href = window.__VP_ROUTE_URL__ ? window.__VP_ROUTE_URL__("/login") : "../login/";',
        )
        txt = txt.replace(
            'navigator.serviceWorker.register("/sw.js")',
            'navigator.serviceWorker.register(window.__VP_ROUTE_URL__ ? window.__VP_ROUTE_URL__("sw.js") : "./sw.js")',
        )
        js_path.write_text(txt, encoding="utf-8")

    # 2. Build root manifest.json & sw.js for GitHub Pages subpath
    manifest = json.loads((STATIC_SRC_DIR / "manifest.json").read_text(encoding="utf-8"))
    manifest["start_url"] = "./app/"
    manifest["scope"] = "./"
    for ic in manifest.get("icons", []):
        ic["src"] = ic["src"].replace("/static/", "./static/")
    for sc in manifest.get("shortcuts", []):
        sc["url"] = sc["url"].replace("/app", "./app/")
    (DOCS_DIR / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    sw_code = f"""/* VeloPass GitHub Pages Static Service Worker (v{ASSET_VER}) */
const CACHE_NAME = "velopass-ghpages-v{ASSET_VER}";
const STATIC_ASSETS = [
  "./",
  "./static/icons/logo.svg",
  "./static/icons/icon-192.svg",
  "./static/icons/icon-512.svg",
  "./manifest.json"
];

self.addEventListener("install", (event) => {{
  self.skipWaiting();
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS)).catch(() => {{}})
  );
}});

self.addEventListener("activate", (event) => {{
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
}});

self.addEventListener("fetch", (event) => {{
  const url = new URL(event.request.url);
  if (url.pathname.includes("/api/") || event.request.method !== "GET") return;
  event.respondWith(
    fetch(event.request)
      .then((res) => {{
        if (res && res.status === 200) {{
          const clone = res.clone();
          caches.open(CACHE_NAME).then((c) => c.put(event.request, clone));
        }}
        return res;
      }})
      .catch(() => caches.match(event.request))
  );
}});
"""
    (DOCS_DIR / "sw.js").write_text(sw_code, encoding="utf-8")
    (DOCS_DIR / ".nojekyll").write_text("", encoding="utf-8")

    # 3. Render Auth pages (docs/index.html, docs/login/index.html, docs/register/index.html)
    raw_auth = render_jinja_template("auth.html", app_name="VeloPass", forbidden_notice=None)
    raw_auth = raw_auth.replace("</form>\n\n      <!-- REGISTER FORM", f"</form>\n{QUICK_LOGIN_HTML}\n      <!-- REGISTER FORM", 1)
    raw_auth = raw_auth.replace(
        'if (location.pathname === "/register") switchTab("register");',
        'if (location.pathname.includes("/register")) switchTab("register");',
    )
    raw_auth = raw_auth.replace(
        'if (location.pathname === "/forgot-password") switchTab("forgot");',
        'if (location.pathname.includes("/forgot-password")) switchTab("forgot");',
    )
    raw_auth = raw_auth.replace(
        'window.location.href = data.redirect_to || "/app";',
        'window.location.href = data.redirect_to || (window.__VP_ROUTE_URL__ ? window.__VP_ROUTE_URL__("/app") : "./app/");',
    )
    raw_auth = raw_auth.replace(
        'window.location.href = loginData.redirect_to || "/app";',
        'window.location.href = loginData.redirect_to || (window.__VP_ROUTE_URL__ ? window.__VP_ROUTE_URL__("/app") : "./app/");',
    )
    raw_auth = raw_auth.replace("    })();", f"{QUICK_LOGIN_JS}\n    }})();", 1)

    (DOCS_DIR / "index.html").write_text(rewrite_html_for_static(raw_auth, "./"), encoding="utf-8")
    for sub in ("login", "register"):
        sub_dir = DOCS_DIR / sub
        sub_dir.mkdir(parents=True, exist_ok=True)
        (sub_dir / "index.html").write_text(rewrite_html_for_static(raw_auth, "../"), encoding="utf-8")

    # 4. Render User App (docs/app/index.html)
    raw_user = render_jinja_template(
        "user_app.html",
        app_name="VeloPass",
        session_user={
            "user_id": 2,
            "username": "nguyenvana",
            "full_name": "Nguyễn Văn A",
            "role": "USER",
            "csrf_token": "static-gh-pages-csrf",
        },
    )
    app_dir = DOCS_DIR / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / "index.html").write_text(rewrite_html_for_static(raw_user, "../"), encoding="utf-8")

    # 5. Render Admin App & Live Camera QR Scanner (docs/admin/index.html)
    raw_admin = render_jinja_template(
        "admin_app.html",
        app_name="VeloPass",
        session_user={
            "user_id": 1,
            "username": "admin",
            "full_name": "Điều hành Trung tâm VeloPass",
            "role": "SUPER_ADMIN",
            "csrf_token": "static-gh-pages-csrf",
        },
    )
    admin_dir = DOCS_DIR / "admin"
    admin_dir.mkdir(parents=True, exist_ok=True)
    (admin_dir / "index.html").write_text(rewrite_html_for_static(raw_admin, "../"), encoding="utf-8")

    # 6. SPA 404 fallback for GitHub Pages
    fallback_404 = """<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="UTF-8" />
  <meta http-equiv="refresh" content="0; url=./" />
  <title>VeloPass — Đang chuyển hướng...</title>
  <script>
    const p = window.location.pathname;
    if (p.includes("/Design-Thinking-prototype-2/")) {
      const root = p.split("/Design-Thinking-prototype-2/")[0] + "/Design-Thinking-prototype-2/";
      window.location.replace(root);
    } else {
      window.location.replace("./");
    }
  </script>
</head>
<body></body>
</html>
"""
    (DOCS_DIR / "404.html").write_text(fallback_404, encoding="utf-8")
    print(f"[OK] Built GitHub Pages static bundle at: {DOCS_DIR}")


if __name__ == "__main__":
    build()
