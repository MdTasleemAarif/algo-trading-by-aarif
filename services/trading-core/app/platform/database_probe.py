"""Read-only cloud database probe with credential-safe diagnostics."""
from app.platform.configuration import configuration_errors


def check_database(environment) -> int:
    errors = configuration_errors(environment)
    for error in errors:
        print("FAIL:", error)
    if errors:
        return 2
    url = environment.get("DATABASE_URL", "").strip()
    if not url:
        print("FAIL: DATABASE_URL is required for this cloud PostgreSQL check")
        return 2
    try:
        import psycopg
        settings = {key: environment[variable] for key, variable in (("sslmode", "PGSSLMODE"), ("sslrootcert", "PGSSLROOTCERT")) if environment.get(variable)}
        with psycopg.connect(url, connect_timeout=10, **settings) as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            healthy = connection.execute("SELECT 1").fetchone()[0] == 1
            encrypted = bool(connection.pgconn.ssl_in_use)
        if not healthy or not encrypted:
            print("FAIL: Cloud PostgreSQL must answer over an encrypted connection")
            return 2
        print("PASS: PostgreSQL reachable; TLS active; no application data changed")
        return 0
    except Exception as error:
        print("FAIL: Database connection check failed (" + type(error).__name__ + ")")
        print("Check endpoint/network reachability, database password and SSL configuration privately.")
        return 2
