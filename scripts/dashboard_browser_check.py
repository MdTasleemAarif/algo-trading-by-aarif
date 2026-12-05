#!/usr/bin/env python3
"""Check dashboard loading recovery with intercepted APIs, without broker access.

Start the dashboard, then run this with --url http://localhost:3100.
Requires Playwright and its Chromium browser; no account credentials are used.
"""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Error, expect, sync_playwright


SNAPSHOT = {
    "mode": "PAPER", "as_of": "2026-12-02T12:00:00+00:00",
    "equity": "2000", "available_cash": "2000", "net_realised_pnl": "0",
    "fees": "0", "tds_credit": "0", "policy": {},
    **{name: [] for name in (
        "accounts", "positions", "orders", "trades", "decisions", "controls",
        "models", "instruments", "quotes", "news",
    )},
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://localhost:3100")
    parser.add_argument("--screenshots", default="evidence/dashboard-loading")
    args = parser.parse_args()
    parsed = urlparse(args.url)
    if parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        parser.error("Use an isolated local dashboard; production is not tested here")
    screenshots = Path(args.screenshots)
    screenshots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 1000}, service_workers="block")
        state = {"status": "healthy", "readiness": "pending"}
        calls = Counter()
        errors = []
        pending = []

        def intercept(route):
            path = urlparse(route.request.url).path.removeprefix("/api")
            calls[path] += 1
            if path == "/auth/me":
                route.fulfill(json={"username": "test-owner", "csrf": "test-only-csrf"})
            elif path == "/auth/setup-status":
                route.fulfill(json={"owner_configured": True})
            elif path == "/auth/logout":
                route.fulfill(json={"logged_out": True})
            elif path == "/status":
                if state["status"] == "pending":
                    pending.append(route)
                    return  # Leave the fetch unanswered to exercise its real timeout.
                if state["status"] == "error":
                    route.fulfill(status=503, json={"error": "CORE_UNAVAILABLE"})
                elif state["status"] == "html":
                    route.fulfill(status=502, content_type="text/html", body="<h1>Bad gateway</h1>")
                elif state["status"] == "expired":
                    route.fulfill(status=401, json={"detail": "Authentication required"})
                else:
                    route.fulfill(json=SNAPSHOT)
            elif path == "/readiness":
                if state["readiness"] == "pending":
                    pending.append(route)
                    return
                route.fulfill(status=503, json={"error": "CORE_UNAVAILABLE"})
            else:
                route.fulfill(status=404, json={"error": "Unexpected test request"})

        context.route("**/api/**", intercept)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(args.url)
        expect(page.get_by_text("Economic equity", exact=True)).to_be_visible(timeout=30000)
        assert calls["/readiness"] == 0, "Account display must not depend on live-readiness requests"
        expect(page.locator("header").get_by_role("button", name="Sign out", exact=True)).to_have_count(1)
        expect(page.locator("aside").get_by_role("button", name="Sign out", exact=True)).to_have_count(0)
        page.get_by_role("button", name="Orders", exact=False).first.click()
        expect(page.get_by_role("heading", name="Order history", exact=True)).to_be_visible()
        page.get_by_role("button", name="Risk & controls", exact=False).click()
        expect(page.get_by_role("heading", name="Persistent controls", exact=True)).to_be_visible()
        expect(page.get_by_text("Checking live readiness", exact=False)).to_be_visible()
        assert calls["/readiness"] == 1
        page.get_by_role("button", name="Orders", exact=False).first.click()
        page.screenshot(path=str(screenshots / "orders-desktop.png"), full_page=True)
        page.set_viewport_size({"width": 390, "height": 844})
        expect(page.locator("header").get_by_role("button", name="Sign out", exact=True)).to_be_visible()
        page.screenshot(path=str(screenshots / "orders-mobile.png"), full_page=True)
        page.locator("header").get_by_role("button", name="Sign out", exact=True).click()
        expect(page.get_by_role("heading", name="Welcome back.")).to_be_visible()
        assert calls["/auth/logout"] == 1
        print("PASS: account/orders render independently of readiness; sign out is in the header on desktop/mobile", flush=True)

        page.set_viewport_size({"width": 1440, "height": 1000})
        for failure in ("error", "html"):
            state["status"] = failure
            page.goto(args.url)
            expect(page.get_by_role("heading", name="Account data unavailable")).to_be_visible()
            expect(page.get_by_text("The trading backend is unavailable.", exact=False)).to_be_visible()
            state["status"] = "healthy"
            page.get_by_role("button", name="Retry connection").click()
            expect(page.get_by_text("Economic equity", exact=True)).to_be_visible()
        print("PASS: API and HTML gateway errors show a retry action and recover", flush=True)

        state["readiness"] = "error"
        page.get_by_role("button", name="Risk & controls", exact=False).click()
        expect(page.get_by_role("heading", name="Persistent controls", exact=True)).to_be_visible()
        expect(page.get_by_text("Live readiness is unavailable.", exact=False)).to_be_visible()
        expect(page.get_by_role("button", name="Retry readiness check")).to_be_visible()
        print("PASS: readiness failures do not hide account controls", flush=True)

        state["status"] = "pending"
        before = calls["/status"]
        page.goto(args.url)
        expect(page.get_by_text("Loading account records", exact=False)).to_be_visible()
        expect(page.get_by_role("heading", name="Account data unavailable")).to_be_visible(timeout=25000)
        expect(page.get_by_text("did not respond within 20 seconds", exact=False)).to_be_visible()
        assert calls["/status"] - before == 1, "Slow requests must not accumulate overlapping polls"
        page.screenshot(path=str(screenshots / "backend-timeout.png"), full_page=True)
        state["status"] = "healthy"
        page.get_by_role("button", name="Retry connection").click()
        expect(page.get_by_text("Economic equity", exact=True)).to_be_visible()
        print("PASS: unanswered requests time out, polling does not overlap, and retry loads records", flush=True)

        state["status"] = "expired"
        page.goto(args.url)
        expect(page.get_by_role("heading", name="Welcome back.")).to_be_visible()
        expect(page.get_by_text("Economic equity", exact=True)).to_have_count(0)
        assert not errors, errors
        print("PASS: expired sessions return to login; no browser runtime errors", flush=True)
        for route in pending:
            try:
                route.abort()
            except Error:
                pass  # The browser may already have cancelled a timed-out fetch.
        context.unroute_all(behavior="ignoreErrors")
        context.close()
        browser.close()


if __name__ == "__main__":
    main()
