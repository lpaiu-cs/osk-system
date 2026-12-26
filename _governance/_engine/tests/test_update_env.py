"""Exercise release staging in disposable vaults. All pip installs use a local fixture wheel."""
import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
import importlib.resources
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import venv
import zipfile

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))
from osk import core, env_boot, epoch, update_env as U, update_state, update_txn
from osk.vault import Vault


def wheel(folder):
    name = "osk_fixture-1.0"
    with zipfile.ZipFile(folder / f"{name}-py3-none-any.whl", "w") as whl:
        meta = f"{name}.dist-info"
        whl.writestr(f"{meta}/METADATA", "Metadata-Version: 2.1\nName: osk-fixture\nVersion: 1.0\n")
        whl.writestr(f"{meta}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        whl.writestr(f"{meta}/RECORD", "")
        for module in ("mcp/__init__", "mcp/server/__init__", "mcp/server/fastmcp", "yaml", "pydantic",
                       "numpy", "rank_bm25", "zstandard", "psutil"):
            whl.writestr(module + ".py", "")
        if os.name == "nt":
            for name in ("tzdata", "tzdata/zoneinfo", "tzdata/zoneinfo/Asia"):
                whl.writestr(name + "/__init__.py", "")
            data = importlib.resources.files("tzdata.zoneinfo.Asia").joinpath("Seoul").read_bytes()
            whl.writestr("tzdata/zoneinfo/Asia/Seoul", data)


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "test vault"
        self.root.mkdir()
        self.vault = Vault.open(self.root)
        env = mock.patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                              OSK_VAULT_ROOT=str(self.root), OSK_UPDATE_CHECK="0")
        env.start()
        self.addCleanup(env.stop)
        self.engine = self.root / U.ENGINE
        self.tree = self.home / "bundle"
        incoming = self.tree / U.ENGINE
        (incoming / "osk").mkdir(parents=True)
        (incoming / "osk/__init__.py").touch()
        shutil.copyfile(ENGINE / "osk/env_boot.py", incoming / "osk/env_boot.py")
        (incoming / "osk/cli.py").write_text(
            'if __name__ == "__main__":\n'
            '    from . import env_boot\n    env_boot.dispatch()\n'
            '    import os,sys,json,zstandard,threading\n'
            '    timer=threading.Timer(10,os._exit,[5]); timer.start()\n'
            '    print(json.dumps([sys.prefix,sys.argv[1:],sys.stdin.read()]))\n'
            '    timer.cancel()\n')
        (incoming / "mcp_server.py").write_text("from mcp.server import fastmcp\n")
        (incoming / "requirements.txt").write_text("osk-fixture\n")
        (incoming / "constraints.txt").write_text("osk-fixture==1.0\n")
        self.files = {p.relative_to(self.tree).as_posix(): core.sha256_file(p)
                      for p in incoming.rglob("*") if p.is_file()}
        self.attest()
        shutil.copytree(incoming, self.engine)
        (self.engine / "constraints.txt").write_text("# older contract\n")
        self.launcher = self.root / ".venv" / env_boot.PYTHON
        self.pointer = self.root / U.POINTER

    def attest(self):
        (self.tree / "release.json").write_text(json.dumps({"version": "v7.0.0", "files": self.files}))

    def fake_launcher(self):
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_bytes(b"keep")

    def install_specs(self):
        for name in U.SPECS:
            shutil.copyfile(self.tree / U.ENGINE / name, self.engine / name)

    @staticmethod
    def fake_stage(py, args, step, timeout=90):
        if step in ("imports", "runtime"):
            return b'{"python":[3,12,0]}'
        if step == "creation":
            folder = Path(args[-1])
            (folder / "pyvenv.cfg").touch()
            (folder / env_boot.PYTHON).parent.mkdir()
            (folder / env_boot.PYTHON).touch()

    def test_release_specs_decode_with_legacy_pip_on_cp949(self):
        # The installed updater reads the incoming files before it can use the new
        # launcher. Model pip 24.2's coding declaration and locale fallback (#547)
        # even on runners where pip already defaults to UTF-8.
        for name in U.SPECS:
            with self.subTest(name=name):
                data = (ENGINE / name).read_bytes()
                cookie = re.match(rb"#.*?coding[:=]\s*([-\w.]+)", data)
                encoding = cookie[1].decode("ascii") if cookie else "cp949"
                self.assertEqual(data.decode(encoding), data.decode("utf-8"))

    def test_environment_python_forces_utf8_in_isolated_mode(self):
        with mock.patch.dict(os.environ, PYTHONUTF8="0"):
            code = "import sys; print(sys.flags.isolated, sys.flags.utf8_mode)"
            flags = U._run(Path(sys.executable), ["-c", code], "runtime")
        self.assertEqual(flags.strip(), b"1 1")

    def test_offline_wheel_dispatches_real_python_and_keeps_the_open_launcher(self):
        venv.EnvBuilder(with_pip=False).create(self.root / ".venv")
        wheel(self.home)
        checked = []
        run = U._run
        def offline(py, args, step, timeout=90):
            checked.append(step)
            if "install" in args:
                self.assertIn("-c", args)
                args = [*args, "--no-index", "--find-links", str(self.home)]
            return run(py, args, step, timeout)
        with self.launcher.open("rb") as locked, mock.patch.object(U, "_run", offline):
            initial = locked.read()
            staged = U.prepare(self.vault, self.tree)
            self.assertEqual(checked, ["creation", "pip install", "pip check", "imports", "MCP startup"])
            self.assertFalse(self.pointer.exists())
            self.assertEqual(U.python(self.vault), self.launcher)
            self.install_specs()
            old = epoch.measure_at(self.engine)
            U.activate(self.vault, staged)
            self.assertNotEqual(epoch.measure_at(self.engine), old)
            active = U.python(self.vault)
            self.assertFalse(active.is_relative_to(self.root))
            self.assertEqual(self.launcher.read_bytes(), initial)
            self.assertEqual(json.loads(self.pointer.read_bytes()), {"generation": staged["generation"]})
            # Only the shell running setup changed. The selected environment is still valid.
            with mock.patch.object(U, "sys", version_info=(3, 99, 0)):
                self.assertTrue(U.compatible(self.vault))
                self.assertIsNone(U.prepare(self.vault, self.tree))
            self.assertFalse(U.ready(active, {**staged["runtime"], "python": [3, 99, 0]}))
            env = dict(os.environ, PYTHONPATH=str(self.engine))
            result = subprocess.run([str(self.launcher), "-B", "-m", "osk.cli", "two words"], env=env,
                                    cwd=self.root, text=True, capture_output=True, input="stdin", timeout=25)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), [str(active.parent.parent), ["two words"], "stdin"])
            (self.engine / "requirements.txt").write_text("# changed on another machine\n")
            self.assertFalse(U.compatible(self.vault))

    def test_every_failed_stage_keeps_the_previous_environment(self):
        self.fake_launcher()
        self.pointer.parent.mkdir()
        self.pointer.write_bytes(b'{"generation":"ffffffffffffffffffffffff"}')
        for step in ("creation", "pip install", "pip check", "imports", "MCP startup"):
            def fail(py, args, label, timeout=90):
                if label == step:
                    raise update_state.UpdateError(label)
                return self.fake_stage(py, args, label)
            with self.subTest(step=step), mock.patch.object(U, "_run", fail):
                with self.assertRaisesRegex(update_state.UpdateError, step):
                    U.prepare(self.vault, self.tree)
                self.assertEqual(self.pointer.read_bytes(), b'{"generation":"ffffffffffffffffffffffff"}')
                self.assertEqual(self.launcher.read_bytes(), b"keep")
                self.assertFalse(any(self.home.glob(".osk/envs/*/*")))

    @unittest.skipUnless(sys.platform == "darwin", "macOS directory spellings")
    def test_selected_environment_survives_apfs_spelling_changes(self):
        import hashlib
        import unicodedata
        root = self.home / "Mac 한글"
        root.mkdir()
        generation = "a" * 24
        original = env_boot.location(root, generation)
        key = hashlib.sha256(os.fsencode(root)).hexdigest()[:16]
        self.assertEqual(original.parent.name, key)
        original.mkdir(parents=True)
        self.fake_stage(None, [str(original)], "creation")
        (original / env_boot.RECEIPT).write_text(json.dumps({"generation": generation}))
        (root / ".osk").mkdir()
        env_boot.pointer(root).write_text(json.dumps({"generation": generation}))
        for name in (root.name.upper(), unicodedata.normalize("NFD", root.name)):
            alias = root.with_name(name)
            if not alias.exists() or not alias.samefile(root):
                continue
            self.assertEqual(env_boot.selected(alias), original / env_boot.PYTHON)
            self.assertEqual(env_boot.location(alias, "b" * 24), original.with_name("b" * 24))
            # A previous engine may have installed a generation using the caller's spelling.
            old_key = hashlib.sha256(os.fsencode(alias)).hexdigest()[:16]
            old = self.home / ".osk/envs" / old_key / ("c" * 24)
            old.mkdir(parents=True)
            self.assertEqual(env_boot.location(alias, old.name), old)
            old.rmdir()
            old.symlink_to(original, target_is_directory=True)
            with self.assertRaises(ValueError):
                env_boot.location(alias, old.name)
            with mock.patch.object(sys, "prefix", str(alias / ".venv")):
                self.assertEqual(env_boot.redirect(root), original / env_boot.PYTHON)
            with mock.patch.object(sys, "prefix", str(self.root / ".venv")):
                self.assertIsNone(env_boot.redirect(alias))

    def test_vault_alias_follows_the_selected_environment(self):
        alias = self.home / "alias"
        try:
            alias.symlink_to(self.root, target_is_directory=True)
        except OSError:
            self.skipTest("This account cannot create symbolic links")
        self.fake_launcher()
        with mock.patch.object(sys, "prefix", str(alias / ".venv")):
            self.assertIsNone(env_boot.redirect(self.root))
            with mock.patch.object(U, "_run", self.fake_stage):
                staged = U.prepare(self.vault, self.tree)
            self.pointer.parent.mkdir(exist_ok=True)
            self.pointer.write_text(json.dumps({"generation": staged["generation"]}))
            self.assertEqual(env_boot.redirect(self.root), env_boot.selected(self.root))

    def test_saved_cli_and_workers_follow_a_switch_from_an_older_generation(self):
        def generation(name):
            folder = env_boot.location(self.root, name)
            venv.EnvBuilder(with_pip=False, symlinks=False).create(folder)
            (folder / env_boot.RECEIPT).write_text(json.dumps({"generation": name}))
            return folder

        old, new = generation("a" * 24), generation("b" * 24)
        self.pointer.parent.mkdir()
        self.pointer.write_text(json.dumps({"generation": old.name}))
        shutil.copyfile(ENGINE / "osk/epoch.py", self.engine / "osk/epoch.py")
        (self.engine / "zstandard.py").touch()
        (self.engine / "osk/worker.py").write_text(
            "import sys,pathlib\npathlib.Path('worker.txt').write_text(sys.prefix, encoding='utf-8')\n")
        env = dict(os.environ, PYTHONPATH=str(self.engine))
        with (mock.patch.object(sys, "prefix", str(old)),
              mock.patch.object(sys, "executable", str(old / env_boot.PYTHON)),
              mock.patch.object(core, "__file__", str(self.engine / "osk/core.py")),
              mock.patch.object(core, "shell_join", side_effect=list)):
            saved = core.cli_command(self.vault, "two words")
            self.assertIsNone(env_boot.redirect(self.root))
            self.pointer.write_text(json.dumps({"generation": new.name}))
            self.assertIsNone(env_boot.redirect(self.home / "other vault"))
            worker = core.spawn_worker(self.vault, "osk.worker")
            self.assertEqual(worker.wait(timeout=20), 0)
        self.assertEqual((self.root / "worker.txt").read_text(encoding="utf-8"), str(new))
        result = subprocess.run(saved, env=env, cwd=self.root, text=True, capture_output=True,
                                input="stdin", timeout=20, check=True)
        self.assertEqual(json.loads(result.stdout), [str(new), ["two words"], "stdin"])
        # A switch between dispatch and the first engine import must still fence this process.
        for folder in (old, new):
            check = subprocess.run([folder / env_boot.PYTHON, "-B", "-c",
                                    "from osk import epoch; print(epoch.loaded()==epoch.on_disk())"],
                                   env=env, cwd=self.root, text=True, capture_output=True, timeout=20, check=True)
            self.assertEqual(check.stdout.strip(), str(folder == new))

    def test_interrupted_transaction_restores_engine_and_local_generation_as_a_pair(self):
        self.fake_launcher()
        with mock.patch.object(U, "_run", self.fake_stage):
            timings = {}
            first = U.prepare(self.vault, self.tree, timings=timings)
            self.assertEqual(set(timings), {"env_create_s", "env_install_s", "env_verify_s"})
            self.assertNotIn("timings", first)
            self.install_specs()
            U.activate(self.vault, first)
            prior = U.python(self.vault)
            spec = f"{U.ENGINE}/requirements.txt"
            (self.tree / spec).write_text("# another release\n")
            self.files[spec] = core.sha256_file(self.tree / spec)
            self.attest()
            second = U.prepare(self.vault, self.tree)
            with self.assertRaises(ValueError):
                U.activate(self.vault, second)
            for done in (False, True):
                update_txn.txn_begin(self.vault, "transaction", "v7.0.0", [spec, U.POINTER])
                self.install_specs()
                U.activate(self.vault, second)
                new = U.python(self.vault)
                self.assertTrue(prior.is_file())
                self.assertNotEqual(prior, new)
                rows = [{"kind": "done", "txn": "transaction"}] if done else []
                self.assertEqual(update_txn.txn_recover(self.vault, rows), "roll-forward" if done else "rollback")
                self.assertEqual(U.python(self.vault), new if done else prior)
                self.assertEqual(core.sha256_file(self.root / spec),
                                 (second if done else first)["specs"]["requirements.txt"])

    def test_attestation_only_and_no_implicit_execution_of_extra_bundle_files(self):
        self.fake_launcher()
        extra = self.tree / U.ENGINE / "unlisted.py"
        extra.write_text("raise RuntimeError()")
        with mock.patch.object(U, "_stage", side_effect=lambda v, e, timings: (e / extra.name).exists()) as stage:
            self.assertFalse(U.prepare(self.vault, self.tree))
            self.assertTrue(stage.called)
            stage.reset_mock()
            del self.files[f"{U.ENGINE}/constraints.txt"]
            self.attest()
            with self.assertRaises(update_state.UpdateError):
                U.prepare(self.vault, self.tree)
            stage.assert_not_called()
            del self.files[f"{U.ENGINE}/osk/env_boot.py"]
            self.attest()
            self.assertIsNone(U.prepare(self.vault, self.tree))

    def test_invalid_selectors_and_aliases_never_launch_an_arbitrary_path(self):
        self.fake_launcher()
        self.pointer.parent.mkdir()
        for bad in ("../bin", "C:/bin", "g" * 24, None):
            self.pointer.write_text(json.dumps({"generation": bad}))
            with self.assertRaises(ValueError):
                env_boot.selected(self.root)
        self.pointer.unlink()
        try:
            self.pointer.symlink_to(self.launcher)
        except OSError:
            self.skipTest("This account cannot create symbolic links")
        with self.assertRaises(update_state.UpdateError):
            U.prepare(self.vault, self.tree)
        self.assertEqual(self.launcher.read_bytes(), b"keep")

    def test_unrecorded_legacy_environment_is_staged_once_even_after_a_git_only_update(self):
        self.fake_launcher()
        self.install_specs()
        with mock.patch.object(U, "_run", self.fake_stage):
            self.assertTrue(U.compatible(self.vault, allow_legacy=True))
            self.assertIsNotNone(U.prepare(self.vault, self.tree))
            (self.engine / "requirements.txt").write_text("osk-fixture\nnew-dependency\n")
            self.assertFalse(U.compatible(self.vault))
            repaired = U.repair(self.vault)
            self.assertNotEqual(repaired, self.launcher)
            self.assertTrue(U.compatible(self.vault))
            self.assertEqual(self.launcher.read_bytes(), b"keep")

    def test_missing_imports_force_staging_and_timeout_is_an_update_error(self):
        self.fake_launcher()
        self.install_specs()
        (self.root / ".venv" / env_boot.RECEIPT).write_text(json.dumps(
            {"runtime": {"python": [3, 12, 0]}, "specs": U._specs(self.engine)}))
        with mock.patch.object(U, "ready", return_value=False), mock.patch.object(U, "_stage") as stage:
            U.prepare(self.vault, self.tree)
            stage.assert_called_once()
        with mock.patch.object(U.subprocess, "run", side_effect=subprocess.TimeoutExpired("pip", 2)):
            with self.assertRaisesRegex(update_state.UpdateError, "pip check"):
                U._run(self.launcher, ["-m", "pip", "check"], "pip check")

    def test_first_install_then_device_local_repair_and_recovery_guard(self):
        with mock.patch.object(U, "_run", self.fake_stage):
            self.assertEqual(U.initialize(self.vault, self.engine), self.launcher)
            self.assertTrue(U.compatible(self.vault))
            with self.assertRaises(update_state.UpdateError):
                U.initialize(self.vault, self.engine)
            self.install_specs()
            self.assertFalse(U.compatible(self.vault))
            update_txn.txn_begin(self.vault, "interrupted", "v7.0.0", [U.POINTER])
            with self.assertRaises(update_state.UpdateError):
                U.repair(self.vault)
            self.assertFalse(self.pointer.exists())
            update_txn.txn_recover(self.vault, [])
            py = U.repair(self.vault)
            self.assertNotEqual(py, self.launcher)
            self.assertTrue(U.compatible(self.vault))

    def test_actual_engine_starts_and_system_python_preview_does_not_install(self):
        U._run(Path(sys.executable), ["-c", U._START, str(ENGINE)], "MCP startup")
        for cmd in ([], ["doctor", "--migrate", "--plan", "--apply"], ["--hooks-only", "--apply"]):
            result = subprocess.run([sys.executable, "-I", "-B", "-S", str(ENGINE / "scripts/setup.py"), *cmd],
                                    cwd=self.root, capture_output=True, timeout=30)
            self.assertEqual(json.loads(result.stdout)["state"], "missing", result.stderr)
            self.assertFalse(self.launcher.parent.parent.exists())
            self.assertFalse(self.pointer.exists())


if __name__ == "__main__":
    unittest.main()
