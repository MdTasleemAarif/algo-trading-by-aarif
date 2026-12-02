#!/usr/bin/env python3
from pathlib import Path
from source_integrity import check_sources
root = Path(__file__).resolve().parents[1]
required = ['package.json','scripts/run_web.mjs','README.md','START_HERE.md','BUILD_REPORT.md','docs/KNOWN_LIMITATIONS.md','docker-compose.yml','services/trading-core/app/main.py','services/trading-core/app/platform/engine.py','services/trading-core/app/platform/store.py','services/trading-core/tests/test_v3_platform.py','apps/api/package-lock.json','apps/web/package-lock.json']
missing = [p for p in required if not (root / p).is_file()]
print('Missing files:' if missing else 'Repository structure verified', missing or '')
source_check = check_sources(root)
print('Source files verified:', source_check['checked'])
for failure in source_check['failures']:
    print('FAIL:', failure['path'], failure['reason'])
raise SystemExit(bool(missing) or not source_check['passed'])
