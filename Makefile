.PHONY: test preflight verify
test:
	python scripts/test_all.py
preflight:
	python scripts/preflight.py
verify:
	python scripts/validate_repo.py
	python -m compileall -q services/trading-core/app
