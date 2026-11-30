from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from package_cloud import package


class CloudPackageTests(unittest.TestCase):
    def test_cloud_archive_excludes_secrets_databases_and_dependencies(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            files = {".env": "private-credentials", ".env.example": "DATABASE_URL=", "apps/web/.env.production": "private-token", "services/trading-core/app/main.py": "value = 1\n", "apps/web/node_modules/private.js": "dependency", "services/trading-core/app/__pycache__/main.pyc": "cached", "services/trading-core/data/live.db": "database", "services/trading-core/server.key": "private-key"}
            files["apps/web/.vercel/output/functions/private-config.json"] = "private-build-configuration"
            for name, content in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            destination = root / "bundle.tar.gz"
            package(root, destination)
            with tarfile.open(destination) as archive:
                self.assertEqual(set(archive.getnames()), {".env.example", "services/trading-core/app/main.py"})
