from contextlib import contextmanager,nullcontext
from datetime import datetime,timedelta,timezone
import hashlib,io,json,os
from pathlib import Path
import sys,tempfile,unittest
from types import SimpleNamespace
from unittest.mock import patch
import zipfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from cryptography.fernet import Fernet
from app.platform.pg_recovery import backup_postgres,restore_postgres,connection_environment,native
from app.platform.contracts import TradingError
from app.platform.store import Store,now,database_binding
from app.platform.engine import TradingPlatform
from app.platform.feed_sources import upstox_events


class BackupStore:
    postgres=True
    binding="source-database-fixture"
    database_url="postgresql://fixture:p%40ss@db.example:5432/disposable?sslmode=require"
    @contextmanager
    def transaction(self,write=False):yield SimpleNamespace(sql=lambda query:SimpleNamespace(fetchone=lambda:[160000]))
    def integrity(self):return {"healthy":True}


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.key=Fernet.generate_key()
        self.env=patch.dict(os.environ,{"BACKUP_ENCRYPTION_KEY":self.key.decode(),"UPSTOX_ACCESS_TOKEN":"must-not-leak-to-native-client"});self.env.start()
        self.backup=Path(self.tmp.name)/"snapshot.pg.enc";self.commands=[]

    def tearDown(self):self.env.stop();self.tmp.cleanup()

    def run_native(self,command,**kwargs):
        self.commands.append((command,kwargs["env"]))
        if "--version" in command:return SimpleNamespace(returncode=0,stdout=b"pg_dump (PostgreSQL) 18.0",stderr=b"")
        if "--file" in command:Path(command[command.index("--file")+1]).write_bytes(b"PGDMP-fixture-only")
        return SimpleNamespace(returncode=0,stdout=b"",stderr=b"")

    def make_backup(self):
        with patch("app.platform.pg_recovery.shutil.which",return_value="native-client-fixture"),patch("app.platform.pg_recovery.subprocess.run",side_effect=self.run_native):
            return backup_postgres(BackupStore(),self.backup)

    def test_native_backup_is_encrypted_verified_and_does_not_leak_credentials(self):
        result=self.make_backup();self.assertTrue(result["encrypted"])
        self.assertNotIn(b"PGDMP",self.backup.read_bytes())
        with zipfile.ZipFile(io.BytesIO(Fernet(self.key).decrypt(self.backup.read_bytes()))) as archive:
            self.assertEqual(archive.read("database.dump"),b"PGDMP-fixture-only")
            self.assertEqual(json.loads(archive.read("metadata.json"))["sha256"],hashlib.sha256(b"PGDMP-fixture-only").hexdigest())
        for command,env in self.commands:
            self.assertNotIn("p@ss"," ".join(command));self.assertEqual(env["PGPASSWORD"],"p@ss")
            self.assertNotIn("UPSTOX_ACCESS_TOKEN",env)

    def test_old_native_client_cannot_make_an_incompatible_backup(self):
        with patch("app.platform.pg_recovery.shutil.which",return_value="fixture"),patch("app.platform.pg_recovery.subprocess.run",return_value=SimpleNamespace(returncode=0,stdout=b"pg_dump (PostgreSQL) 15.1",stderr=b"")):
            with self.assertRaises(TradingError) as error:backup_postgres(BackupStore(),self.backup)
        self.assertEqual(error.exception.code,"PG_DUMP_CLIENT_TOO_OLD");self.assertFalse(self.backup.exists())

    def test_backup_can_use_a_direct_endpoint_when_the_application_uses_a_pooler(self):
        direct="postgresql://fixture:direct%40secret@db.project.supabase.co:5432/postgres?sslmode=require"
        pooler="postgresql://fixture.project:session%40secret@aws-fixture.pooler.supabase.com:5432/postgres"
        with patch.object(BackupStore,"database_url",pooler),patch.dict(os.environ,{"BACKUP_DATABASE_URL":direct}),patch("app.platform.pg_recovery.shutil.which",return_value="native-client-fixture"),patch("app.platform.pg_recovery.subprocess.run",side_effect=self.run_native):
            result=backup_postgres(BackupStore(),self.backup)
        self.assertEqual(result["metadata"]["database_binding"],database_binding(direct))
        self.assertTrue(all(env["PGHOST"]=="db.project.supabase.co" for _,env in self.commands))
        self.assertTrue(all(env["PGPASSWORD"]=="direct@secret" for _,env in self.commands))

    def test_backup_rejects_a_different_project_before_native_commands(self):
        with patch.dict(os.environ,{"BACKUP_DATABASE_URL":"postgresql://fixture:secret@db.other.supabase.co:5432/postgres"}),patch("app.platform.pg_recovery.subprocess.run") as command:
            with self.assertRaises(TradingError) as error:
                backup_postgres(BackupStore(),self.backup)
            self.assertEqual(error.exception.code,"BACKUP_DATABASE_MUST_MATCH_APPLICATION")
            command.assert_not_called()

    def test_restore_rejects_a_nonempty_target_before_native_mutation(self):
        self.make_backup()
        connection=SimpleNamespace(execute=lambda query:SimpleNamespace(fetchall=lambda:[("public","existing_money")]))
        with patch("app.platform.pg_recovery.shutil.which",return_value="fixture"),patch("psycopg.connect",return_value=nullcontext(connection)),patch("app.platform.pg_recovery.subprocess.run") as command:
            with self.assertRaises(TradingError) as error:restore_postgres(self.backup,BackupStore.database_url)
            self.assertEqual(error.exception.code,"RESTORE_REQUIRES_EMPTY_DEDICATED_DATABASE");command.assert_not_called()

    def test_restore_control_flow_disables_live_state_and_expires_leases(self):
        self.make_backup();store=Store(self.tmp.name+"/restored.db");TradingPlatform(store)
        with store.transaction() as tx:
            tx.put("live_activations","UPSTOX",{"venue":"UPSTOX","enabled":True})
            tx.put("sessions","secret-session",{"username":"owner"})
            tx.put("service_leases","EXECUTION:UPSTOX",{"name":"EXECUTION:UPSTOX","owner":"old","epoch":3,"expires_at":(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()})
        connection=SimpleNamespace(execute=lambda query:SimpleNamespace(fetchall=lambda:[]))
        recovery_url="postgresql://fixture:p%40ss@db.example:5432/recovery?sslmode=require"
        with patch("app.platform.pg_recovery.shutil.which",return_value="fixture"),patch("psycopg.connect",return_value=nullcontext(connection)),patch("app.platform.pg_recovery.subprocess.run",side_effect=self.run_native),patch("app.platform.pg_recovery.Store",return_value=store):
            result=restore_postgres(self.backup,recovery_url)
        self.assertTrue(result["sessions_revoked"]);self.assertEqual(store.list("sessions"),[])
        self.assertFalse(store.read("live_activations","UPSTOX")["enabled"])
        self.assertTrue(store.read("live_locks","UPSTOX")["latched"])
        self.assertTrue(store.integrity()["healthy"])

    def test_database_identity_ignores_rotated_credentials_but_not_target(self):
        first=database_binding("postgresql://owner:old@database:5432/trading?sslmode=require")
        self.assertEqual(first,database_binding("postgresql://owner:new@database/trading?sslmode=verify-full"))
        self.assertNotEqual(first,database_binding("postgresql://owner:new@database/recovery"))

    def test_restore_rejects_original_database_even_if_it_is_empty(self):
        with patch.object(BackupStore,"binding",database_binding(BackupStore.database_url)):
            self.make_backup()
        connection=SimpleNamespace(execute=lambda query:SimpleNamespace(fetchall=lambda:[]))
        with patch("app.platform.pg_recovery.shutil.which",return_value="fixture"),patch("psycopg.connect",return_value=nullcontext(connection)),patch("app.platform.pg_recovery.subprocess.run") as command:
            with self.assertRaises(TradingError) as error:restore_postgres(self.backup,BackupStore.database_url)
            self.assertEqual(error.exception.code,"RESTORE_TARGET_MUST_DIFFER_FROM_SOURCE_DATABASE");command.assert_not_called()

    def test_native_failures_do_not_publish_secret_bearing_stderr(self):
        with patch("app.platform.pg_recovery.subprocess.run",return_value=SimpleNamespace(returncode=1,stdout=b"",stderr=b"password:private")):
            with self.assertRaises(TradingError) as error:native(["fixture"],{})
        self.assertNotIn("private",str(error.exception))

    def test_official_ohlc_emits_closed_bars_only(self):
        current=datetime.now(timezone.utc);closed=current.replace(second=0,microsecond=0)-timedelta(minutes=1)
        open_bar=current.replace(second=0,microsecond=0)
        def row(at):return {"interval":"I1","ts":str(int(at.timestamp()*1000)),"open":100,"high":101,"low":99,"close":100,"vol":"50"}
        message={"currentTs":str(int(current.timestamp()*1000)),"feeds":{"EQ":{"fullFeed":{"marketFF":{"marketOHLC":{"ohlc":[row(closed),row(open_bar)]}}}}}}
        result=upstox_events(message,{})
        self.assertEqual(len(result),1);self.assertEqual(result[0]["kind"],"CANDLE");self.assertEqual(result[0]["volume"],"50")
