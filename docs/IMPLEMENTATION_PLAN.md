# Implementation and acceptance status — v5

## Delivered

The existing authenticated trading platform now includes the previously identified neural ensemble, execution learner, corporate-action/reference pipeline, FX/third-asset fee and reviewed tax accounting, durable stream/recovery workers, database-clock fencing, replicated PostgreSQL/application deployment definitions and encrypted native PostgreSQL backup/restore.

The added functionality is connected to the running API, worker lifecycle, order planning/risk, accounting/reports and ninth dashboard tab. It is not delivered as disconnected placeholder modules. Tests, dependency pins, CI, setup/recovery guides and a source checksum manifest are included.

See REQUIREMENTS_TRACEABILITY.md for component mapping and KNOWN_LIMITATIONS.md for precise scope.

## Acceptance on your host/account

1. Run the documented paper workflow and scripts/test_all.py against the extracted source.
2. Run the dedicated PostgreSQL contracts and container/cluster deployment on a disposable host environment. Drill backup/restore, failover, fencing, TLS, secrets and monitoring.
3. Supply permitted data, reference/statement sources and supported broker credentials. Verify actual account native stops, charges, settlement and exclusive instrument ownership.
4. Gather credible cost-adjusted historical and model-specific market-quality paper evidence. Synthetic demonstrations do not establish a live edge.
5. Review effective compliance/tax rules and actual hosting/provider costs, then inspect readiness before any small time-limited owner activation.

These are external verification and operating steps, not claims of unimplemented source. No engineering milestone establishes a guaranteed monthly profit.
