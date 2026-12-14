#!/usr/bin/env python3
"""Run the built web -> Nest -> Python stack against temporary PAPER state.

No broker credentials are inherited. Optional browser QA uses CHROMIUM_PATH
or an installed Playwright browser. Nothing here sends live orders.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import shutil
import socket
import sys
import tempfile
import time
from datetime import datetime, timezone
from uuid import uuid4

import httpx


ROOT = Path(__file__).resolve().parents[1]


def free_tcp_port():
    """Reserve an unused loopback port number for an isolated local test."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--screenshots")
    parser.add_argument("--output")
    args = parser.parse_args()
    checks = {}
    standalone = ROOT / "apps/web/.next/standalone"
    shutil.copytree(ROOT / "apps/web/.next/static", standalone / ".next/static", dirs_exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="arixa-e2e-") as temporary, ExitStack() as stack:
        # The Next.js rewrite target is embedded during the production build,
        # so retain the configured internal ports. The public web port can be
        # isolated dynamically (port 3000 is commonly occupied by other apps).
        core_port, api_port = 8000, 3001
        manifest=json.loads((standalone/".next/routes-manifest.json").read_text(encoding="utf-8"))
        rewrites=manifest.get("rewrites",{})
        rules=rewrites if isinstance(rewrites,list) else [rule for group in rewrites.values() for rule in group]
        proxy=next((rule for rule in rules if rule.get("source")=="/api/:path*"),{})
        if proxy.get("destination")!=f"http://127.0.0.1:{api_port}/:path*":
            raise RuntimeError("E2E requires a local API build. Set CORE_API_URL=http://127.0.0.1:3001 before npm run build:web")
        web_port = free_tcp_port()
        while web_port in {core_port, api_port}:
            web_port = free_tcp_port()
        env = dict(os.environ)
        for key in list(env):
            if key.startswith(("UPSTOX_", "COINDCX_", "NEWS_", "LLM_", "ALERT_", "REFERENCE_")) or key in {"DATABASE_URL", "BACKUP_DATABASE_URL", "RESTORE_DATABASE_URL", "PGSSLMODE", "PGSSLROOTCERT", "ADMIN_PASSWORD", "ADMIN_API_KEY", "ENCRYPTED_BACKUP_DIRECTORY", "AUTO_RETRAIN_ENABLED", "APP_ENCRYPTION_KEY", "BACKUP_ENCRYPTION_KEY"}:
                env.pop(key)
        from cryptography.fernet import Fernet
        env.update(APP_ENV="development",APP_ENCRYPTION_KEY=Fernet.generate_key().decode(),NEWS_ENABLED="false",AUTO_RETRAIN_ENABLED="false")
        env.update(PYTHONPATH=str(ROOT / "services/trading-core"), PLATFORM_DB_PATH=temporary + "/paper.db", TRADING_MODE="PAPER", ADMIN_USERNAME="owner", ADMIN_PASSWORD="local-testing-only-2026", NEXT_TELEMETRY_DISABLED="1", CORE_URL=f"http://127.0.0.1:{core_port}", CORE_API_URL=f"http://127.0.0.1:{api_port}", ALLOWED_ORIGINS=f"http://127.0.0.1:{web_port}", PORT=str(web_port), HOSTNAME="127.0.0.1")
        processes = []
        for name, command, cwd, overrides in [
            ("core", [sys.executable,"-m","uvicorn","app.main:app","--host","127.0.0.1","--port",str(core_port)], ROOT, {}),
            ("api", ["node","dist/main.js"], ROOT / "apps/api", {"PORT":str(api_port)}),
            ("web", ["node","server.js"], standalone, {}),
        ]:
            log = stack.enter_context(open(Path(temporary) / (name + ".log"), "w+"))
            process = subprocess.Popen(command, cwd=cwd, env={**env, **overrides}, stdout=log, stderr=subprocess.STDOUT)
            processes.append((name, process, log))
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{web_port}", trust_env=False, timeout=30) as client:
                # First-time Windows starts can spend more than 20 seconds loading
                # scientific Python modules and the standalone Next.js bundle.
                # Keep this bounded, but allow a realistic cold-start window.
                last_error = "no response"
                for attempt in range(300):
                    try:
                        response = client.get("/api/health")
                        if response.status_code == 200:
                            break
                        last_error = f"HTTP {response.status_code}: {response.text[-500:]}"
                    except httpx.HTTPError as exc:
                        last_error = str(exc)
                    for name, process, log in processes:
                        if process.poll() is not None:
                            log.seek(0)
                            raise RuntimeError(name + " failed: " + log.read()[-2000:])
                    time.sleep(0.2)
                else:
                    diagnostics = []
                    for name, _, log in processes:
                        log.flush()
                        log.seek(0)
                        diagnostics.append(f"--- {name} ---\n{log.read()[-2000:]}")
                    raise RuntimeError(
                        "Stack did not become ready within 60 seconds; "
                        f"last request error: {last_error}\n" + "\n".join(diagnostics)
                    )
                checks["web_serves"] = client.get("/").status_code == 200
                checks["unauthenticated_account_denied"] = client.get("/api/status").status_code == 401
                login = client.post("/api/auth/login",json={"username":"owner","password":"local-testing-only-2026"})
                assert login.status_code == 200, login.text
                headers = {"x-csrf-token":login.json()["csrf"]}
                checks["login_cookie_through_proxy"] = client.get("/api/status").status_code == 200
                checks["csrf_enforced_through_proxy"] = client.post("/api/paper/demo").status_code == 403
                assert client.post("/api/paper/demo", headers=headers).status_code == 200
                entry = client.post("/api/paper/orders", headers=headers, json={"venue":"UPSTOX","instrument_id":"PAPER_EQ","request_id":str(uuid4()),"limit_price":"100.10","quantity":"1","stop_price":"99.00","target_price":"102.00"})
                assert entry.status_code == 200, entry.text
                checks["paper_order_approved"] = entry.json()["status"] == "ACKNOWLEDGED"
                def tick(bid, ask):
                    return client.post("/api/paper/quote", headers=headers, json={"venue":"UPSTOX","instrument_id":"PAPER_EQ","event_id":str(uuid4()),"ts":datetime.now(timezone.utc).isoformat(),"bid":bid,"ask":ask,"available_quantity":"1000"})
                checks["entry_filled_on_subsequent_quote"] = tick("99.98","100").json()["fills"] == 1
                checks["position_visible"] = len(client.get("/api/status").json()["positions"]) == 1
                checks["target_exit_filled"] = tick("102.1","102.12").json()["fills"] == 1
                checks["ledger_reconciles"] = client.post("/api/reconcile",headers=headers).json()["healthy"]
                checks["csv_export"] = client.get("/api/export/trades.csv").status_code == 200
                checks["live_stays_blocked"] = client.post("/api/live/execute",headers=headers,json={"venue":"UPSTOX","instrument_id":"PAPER_EQ","timeframe":"15m"}).status_code == 409
                checks["daily_report"] = client.get("/api/reports/daily").status_code == 200
                checks["live_records_separate_and_empty"] = client.get("/api/live/status").json()["fills"] == []
                checks["mfa_status_available"] = client.get("/api/auth/mfa/status").json()["enabled"] is False
                history_csv = client.get("/api/live/history.csv")
                checks["live_history_export_through_proxy"] = history_csv.status_code == 200 and history_csv.headers.get("x-history-has-more") == "false" and "net_pnl" in history_csv.text
            if args.browser:
                from playwright.sync_api import sync_playwright
                with sync_playwright() as browser_api:
                    browser = browser_api.chromium.launch(headless=True, executable_path=os.getenv("CHROMIUM_PATH") or None, args=["--no-sandbox","--disable-dev-shm-usage","--no-zygote","--use-gl=angle","--use-angle=swiftshader","--disable-vulkan"])
                    page = browser.new_page(viewport={"width":1440,"height":1050})
                    page_errors = []
                    failed_responses = []
                    page.on("pageerror", lambda error: page_errors.append(str(error)))
                    page.on("response", lambda response: failed_responses.append(f"{response.status} {response.url}") if response.status >= 400 else None)
                    page.goto(f"http://127.0.0.1:{web_port}")
                    page.get_by_label("Username", exact=True).fill("owner")
                    page.get_by_label("Password", exact=True).fill("local-testing-only-2026")
                    page.get_by_role("button",name="Open workspace").click()
                    try:
                        page.get_by_role("heading",name="Overview",exact=True).wait_for()
                    except Exception as exc:
                        raise RuntimeError(
                            "Browser login did not reach the dashboard; "
                            f"url={page.url}; failed_responses={failed_responses[-10:]}; "
                            f"page_errors={page_errors[-10:]}; body={page.locator('body').inner_text()[-2000:]}"
                        ) from exc
                    page.get_by_text("Paper performance",exact=True).wait_for()
                    checks["browser_login_dashboard"] = True
                    page.get_by_role("button",name="Real Trading",exact=True).click()
                    page.get_by_role("heading",name="Real trading readiness",exact=True).wait_for()
                    assert page.get_by_role("button",name="Authorize real trading",exact=True).is_disabled()
                    page.get_by_text("Real trading is blocked.",exact=True).wait_for()
                    checks["browser_real_mode_blocked_until_validated"] = True
                    page.get_by_role("button",name="Close",exact=True).click()
                    if args.screenshots:
                        Path(args.screenshots).mkdir(parents=True,exist_ok=True)
                        page.screenshot(path=str(Path(args.screenshots)/"dashboard-desktop.png"),full_page=True)
                    for label in ("Positions","Orders","Research","Risk & controls","News","Audit & exports","Automation & security","Advanced platform"):
                        page.get_by_role("button",name=label,exact=False).first.click()
                        page.get_by_role("heading",name=label,exact=True).wait_for()
                    checks["browser_all_tabs"] = True
                    page.get_by_role("button",name="AI Decision",exact=False).first.click()
                    page.get_by_role("heading",name="AI decision evidence",exact=True).wait_for()
                    page.get_by_role("heading",name="Trend and regime",exact=True).wait_for()
                    checks["browser_closed_candle_decision_dashboard"] = True
                    page.get_by_role("heading",name="Context strategy evidence",exact=True).wait_for()
                    checks["browser_context_strategy_evidence"] = True
                    page.get_by_role("button",name="Advanced platform",exact=False).first.click()
                    page.get_by_role("button",name="Train neural ensemble",exact=True).click()
                    page.get_by_text("DEEP_ENSEMBLE_V1",exact=True).wait_for()
                    checks["browser_neural_ensemble_training"] = True
                    page.get_by_label("Owner review password",exact=True).fill("local-testing-only-2026")
                    page.get_by_label("Reference import JSON",exact=True).fill(json.dumps({"fx_quotes":[{"id":"browser-fixture-fx","asset":"TEST","bid":"10","ask":"10","ts":datetime.now(timezone.utc).isoformat(),"source_url":"https://example.test/SYNTHETIC_REPLAY"}]}))
                    page.get_by_role("button",name="Import reviewed records",exact=True).click()
                    page.get_by_role("button",name="Import reviewed records",exact=True).wait_for(state="visible")
                    page.wait_for_function("Array.from(document.querySelectorAll('pre.json')).some(e => e.textContent.includes('all_succeeded'))")
                    checks["browser_reference_import"] = any(q["id"]=="browser-fixture-fx" for q in page.request.get(f"http://127.0.0.1:{web_port}/api/advanced/status").json()["fx_quotes"])
                    page.get_by_role("button",name="Real Trading History",exact=False).first.click()
                    page.get_by_role("heading",name="Real trading history",exact=True).wait_for()
                    page.get_by_text("No real trades recorded for these filters.",exact=False).wait_for()
                    checks["browser_real_history_paper_separation"] = page.request.get(f"http://127.0.0.1:{web_port}/api/live/history").json()["total"] == 0
                    page.get_by_role("button",name="Automation & security",exact=False).first.click()
                    page.get_by_role("heading",name="Automation & security",exact=True).wait_for()
                    page.get_by_text("Renew Upstox PAPER market data access",exact=True).click()
                    checks["browser_analytics_token_defaults_read_only"] = page.get_by_label("Token type",exact=True).input_value()=="ANALYTICS" and page.get_by_label("Upstox access token",exact=True).get_attribute("type")=="password"
                    page.get_by_text("One-time secure Upstox connection",exact=True).click()
                    checks['browser_auto_auth_defaults_disabled']=not page.get_by_label('Enable automatic daily renewal for this app',exact=True).is_checked() and page.get_by_role('button',name='Save secure Upstox link',exact=True).is_disabled()
                    for label in ('Upstox app API key','Upstox six-digit PIN','Upstox TOTP setup secret'):
                        field=page.get_by_label(label,exact=True)
                        assert field.get_attribute('type')=='password' and field.input_value()==''
                    # Synthetic Google Authenticator export; never real QR data.
                    import base64
                    sys.path.insert(0,str(ROOT/'services/trading-core'))
                    from app.platform.security import totp
                    qr_path=ROOT/'apps/web/tests/fixtures/upstox-test-only-qr.png'
                    qr_data='data:image/png;base64,'+base64.b64encode(qr_path.read_bytes()).decode()
                    qr_secret='GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ'
                    qr_requests=[]
                    def observe_qr(request):qr_requests.append((request.method,request.url,request.post_data or ''))
                    page.on('request',observe_qr)
                    page.evaluate('''async(data)=>{
                      const image=new Image();image.src=data;await image.decode();
                      const canvas=document.createElement('canvas');canvas.width=image.width;canvas.height=image.height;
                      const context=canvas.getContext('2d');context.drawImage(image,0,0);
                      window.__qrTestCanvas=canvas;
                      navigator.mediaDevices.getUserMedia=async()=>{
                        const stream=canvas.captureStream(5);
                        const ticker=setInterval(()=>context.drawImage(image,0,0),100);
                        for(const track of stream.getTracks()){const stop=track.stop.bind(track);track.stop=()=>{clearInterval(ticker);stop();};}
                        window.__qrTestStream=stream;return stream;
                      };
                    }''',qr_data)
                    page.get_by_role('button',name='Scan Upstox QR with camera',exact=True).click()
                    try:page.get_by_text('Upstox QR found.',exact=False).wait_for(timeout=20000)
                    except Exception:
                        print(json.dumps({'stage':'synthetic_qr_camera','alerts':page.get_by_role('alert').all_text_contents(),'video':page.evaluate('''()=>{const v=document.querySelector('video');return v?{readyState:v.readyState,width:v.videoWidth,height:v.videoHeight,active:Boolean(v.srcObject?.active)}:null;}'''),'page_errors':page_errors}),flush=True)
                        if args.screenshots:page.screenshot(path=str(Path(args.screenshots)/'failed-synthetic-qr.png'),full_page=True)
                        raise
                    assert page.evaluate('window.__qrTestStream.getTracks().every(t=>t.readyState === "ended")')
                    assert page.get_by_label('Upstox TOTP setup secret',exact=True).input_value()==''
                    current_counter=int(time.time())//30
                    accepted_codes={totp(qr_secret,current_counter+delta) for delta in (-1,0,1)}
                    wrong_code=next(f'{number:06}' for number in range(10) if f'{number:06}' not in accepted_codes)
                    page.get_by_label('Current Upstox Google Authenticator code',exact=True).fill(wrong_code)
                    page.get_by_role('button',name='Verify and fill Upstox setup secret',exact=True).click()
                    page.get_by_text('The code did not match.',exact=False).wait_for()
                    assert page.get_by_label('Upstox TOTP setup secret',exact=True).input_value()==''
                    page.get_by_label('Current Upstox Google Authenticator code',exact=True).fill(totp(qr_secret,int(time.time())//30))
                    page.get_by_role('button',name='Verify and fill Upstox setup secret',exact=True).click()
                    page.wait_for_function("document.getElementById('upstox-auto-secret').value !== ''")
                    checks['browser_qr_camera_reads_export_and_verifies_code']=page.get_by_label('Upstox TOTP setup secret',exact=True).input_value()==qr_secret
                    checks['browser_qr_stops_camera_after_read']=page.evaluate('window.__qrTestStream.getTracks().every(t=>t.readyState === "ended")')
                    # A permission response arriving after the panel closes is cleaned up.
                    page.evaluate('''()=>{navigator.mediaDevices.getUserMedia=()=>new Promise(resolve=>{window.__lateQrCamera=()=>{const stream=window.__qrTestCanvas.captureStream(5);window.__qrTestStream=stream;resolve(stream);};});}''')
                    page.get_by_role('button',name='Scan Upstox QR with camera',exact=True).click()
                    page.wait_for_function('typeof window.__lateQrCamera === "function"')
                    page.get_by_text('One-time secure Upstox connection',exact=True).click()
                    page.evaluate('window.__lateQrCamera()')
                    page.wait_for_function('window.__qrTestStream.getTracks().every(t=>t.readyState === "ended")')
                    checks['browser_qr_cleans_up_late_camera_permission']=True
                    page.get_by_text('One-time secure Upstox connection',exact=True).click()
                    page.evaluate('''()=>{navigator.mediaDevices.getUserMedia=async()=>{throw new DOMException('Synthetic permission denial','NotAllowedError');};}''')
                    page.get_by_role('button',name='Scan Upstox QR with camera',exact=True).click()
                    page.get_by_text('Camera access was unavailable or denied.',exact=False).wait_for()
                    checks['browser_qr_camera_denial_has_file_fallback']=True
                    page.get_by_label('Or choose a private Upstox QR image',exact=True).set_input_files(str(qr_path))
                    page.get_by_text('Upstox QR found.',exact=False).wait_for()
                    page.get_by_label('Current Upstox Google Authenticator code',exact=True).fill(totp(qr_secret,int(time.time())//30))
                    page.get_by_role('button',name='Verify and fill Upstox setup secret',exact=True).click()
                    page.wait_for_function("document.getElementById('upstox-auto-secret').value !== ''")
                    checks['browser_qr_private_image_fills_verified_secret']=page.get_by_label('Upstox TOTP setup secret',exact=True).input_value()==qr_secret and page.get_by_label('Or choose a private Upstox QR image',exact=True).input_value()==''
                    page.remove_listener('request',observe_qr)
                    checks['browser_qr_image_payload_and_code_stay_local']=all(method in {'GET','HEAD'} and not body and not any(value in url for value in ('otpauth-migration:',qr_secret,'data:image/png')) for method,url,body in qr_requests)
                    page.get_by_label('Upstox app API key',exact=True).fill('unit-browser-only-app-key')
                    page.get_by_label('Upstox six-digit PIN',exact=True).fill('123456')
                    page.get_by_label('Owner password',exact=True).fill('local-testing-only-2026')
                    page.get_by_role('button',name='Save secure Upstox link',exact=True).click()
                    page.wait_for_function("document.getElementById('upstox-auto-secret').value === ''")
                    status=page.request.get(f'http://127.0.0.1:{web_port}/api/venues/UPSTOX/auto-auth').json()
                    checks['browser_auto_auth_secure_setup_clears_secrets']=status['configured'] and not status['enabled'] and not status['token_valid'] and page.get_by_label('Upstox six-digit PIN',exact=True).input_value()==''
                    assert page.request.get(f'http://127.0.0.1:{web_port}/api/live/status').json()['orders']==[]
                    checks['browser_auto_auth_does_not_activate_live']=page.request.get(f'http://127.0.0.1:{web_port}/api/status').json()['mode']=='PAPER'
                    # Explicit display fixture only; no server research or trading record is changed.
                    fixture={"state":"COMPLETE","stage":"SYNTHETIC_UI_FIXTURE","results":[{"venue":"COINDCX","instrument_id":"UI_FIXTURE","state":"INSUFFICIENT_OR_NEGATIVE_EVIDENCE","trade_count":0,"net_pnl":0,"validation":{"blockers":["minimum_30_closed_holdout_trades"]}}]}
                    page.route("**/api/research/context-study",lambda route:route.fulfill(json=fixture))
                    page.get_by_text("Context strategy research and validation",exact=True).click()
                    page.get_by_text("INSUFFICIENT_OR_NEGATIVE_EVIDENCE",exact=True).wait_for(timeout=15000)
                    page.get_by_text("minimum_30_closed_holdout_trades",exact=True).wait_for()
                    checks["browser_negative_study_is_not_shown_as_profitable"] = True
                    checks["browser_study_requires_owner_password"] = page.get_by_role("button",name="Run context study and require validated PAPER strategies",exact=True).is_disabled()
                    page.unroute("**/api/research/context-study")
                    if args.screenshots:
                        page.screenshot(path=str(Path(args.screenshots)/"automation-security.png"),full_page=True)
                    page.get_by_label("Owner password",exact=True).fill("local-testing-only-2026")
                    page.get_by_role("button",name="Set up authenticator",exact=True).click()
                    secret_view=page.get_by_role('heading',name='Authenticator security',exact=True).locator('..').locator('pre.json')
                    secret_view.wait_for()
                    secret=secret_view.inner_text().strip()
                    sys.path.insert(0,str(ROOT/"services/trading-core"))
                    from app.platform.security import totp
                    page.get_by_label("Fresh authenticator code",exact=True).fill(totp(secret,int(time.time())//30+1))
                    page.get_by_role("button",name="Confirm MFA and save recovery codes",exact=True).click()
                    page.get_by_text("Save your recovery codes privately before continuing.",exact=True).wait_for()
                    recovery=page.locator("pre.json").inner_text().splitlines()[0]
                    checks["browser_mfa_setup_and_recovery_display"] = len(recovery)==20
                    page.get_by_role("button",name="I have saved the codes",exact=True).click()
                    page.get_by_label("Username",exact=True).fill("owner")
                    page.get_by_label("Password",exact=True).fill("local-testing-only-2026")
                    page.get_by_label("Authenticator code (when enabled)",exact=True).fill(recovery)
                    page.get_by_label("Use a recovery code",exact=True).check()
                    page.get_by_role("button",name="Open workspace").click()
                    page.get_by_role("heading",name="Overview",exact=True).wait_for()
                    checks["browser_mfa_recovery_login"] = True
                    page.set_viewport_size({"width":390,"height":844})
                    page.get_by_role("button",name="Overview",exact=False).first.click()
                    if args.screenshots:
                        page.screenshot(path=str(Path(args.screenshots)/"dashboard-mobile.png"),full_page=True)
                    checks["mobile_no_horizontal_overflow"] = page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                    checks["browser_no_javascript_errors"] = not page_errors
                    browser.close()
        finally:
            for _, process, _ in reversed(processes):
                process.terminate()
            for _, process, _ in reversed(processes):
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
    result = {"checks":checks,"passed":all(checks.values()),"ts":datetime.now(timezone.utc).isoformat(),"mode":"PAPER","broker_credentials_used":False}
    if args.output:
        Path(args.output).write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps(result,indent=2))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
