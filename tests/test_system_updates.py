"""Verify Linux package detection and scheduling without changing system packages."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from launcher import Engine, ROOT, atomic_json
from system_updates import PACKAGE_QUERIES, UPDATE_UNIT, package_versions, update_marker, versions_path


@unittest.skipUnless(sys.platform.startswith('linux'), 'systemd integration is Linux only')
class SystemUpdatesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.catalog = self.home / 'catalog.json'
        self.catalog.write_bytes((ROOT / 'catalog.json').read_bytes())
        env = patch.dict(os.environ, {'HOME': tmp.name, 'XDG_CONFIG_HOME': str(self.home / '.config')})
        env.start()
        self.addCleanup(env.stop)
        manager = patch('launcher.update_manager', return_value='APT')
        manager.start()
        self.addCleanup(manager.stop)
        self.engine = Engine(self.catalog, home=self.home)

    def test_package_versions(self):
        examples = {
            'APT': ('curl\t8.1-1\tinstalled\nremoved\t1\tconfig-files\n',
                    {'curl': ['8.1-1']}),
            'pacman': ('curl 8.1-1\n', {'curl': ['8.1-1']}),
            'RPM': ('kernel.x86_64\t0:6.1-1\nkernel.x86_64\t0:6.2-1\n',
                    {'kernel.x86_64': ['0:6.1-1', '0:6.2-1']}),
        }
        for manager, (output, expected) in examples.items():
            with self.subTest(manager=manager), patch.object(
                self.engine, 'command', return_value=subprocess.CompletedProcess([], 0, output, '')
            ) as query:
                self.assertEqual(package_versions(self.engine, manager), expected)
                query.assert_called_once_with(PACKAGE_QUERIES[manager], timeout=6)

    def test_opt_in_sets_baseline_and_installs_timer(self):
        marker = update_marker(self.home, 'APT')
        self.assertFalse(marker.exists())
        with patch.object(self.engine, 'command', side_effect=[
            subprocess.CompletedProcess([], 0, 'curl\t1\tinstalled\n', ''),
            subprocess.CompletedProcess([], 0, '', ''),
            subprocess.CompletedProcess([], 0, '', ''),
        ]) as command:
            self.engine.set_system_auto_update(True)
        self.assertTrue(marker.exists())
        self.assertEqual(json.loads(versions_path(self.engine).read_text()), {'curl': ['1']})
        self.assertEqual(command.call_args.args[0], ['systemctl', '--user', 'enable', '--now', f'{UPDATE_UNIT}.timer'])
        service = self.home / f'.config/systemd/user/{UPDATE_UNIT}.service'
        self.assertIn('ConditionPathExists=%h/.local/share/launchcraft/system-update.enabled', service.read_text())
        self.engine.set_system_auto_update(False)
        self.assertFalse(marker.exists())

    def test_scheduled_check_updates_only_portable_apps_after_upgrade(self):
        marker = update_marker(self.home, 'APT')
        marker.parent.mkdir(parents=True)
        path = versions_path(self.engine)
        atomic_json(path, {'curl': ['1']})
        args = ['launchcraft-ctl', '--catalog', str(self.catalog), 'update-installed', '--after-system-update']
        portable = dict(id='portable', installed='1', hidden=False, update=True,
                        source={'type': 'github_release'}, install={'type': 'appimage'})
        native = dict(portable, id='native', install={'type': 'pacman_pkg'})

        profiles = [('curl\t1\tinstalled\n', False), ('curl\t2\tinstalled\n', True)]
        for output, upgraded in profiles:
            with self.subTest(upgraded=upgraded), patch.object(sys, 'argv', args), patch.object(
                Engine, 'command', return_value=subprocess.CompletedProcess([], 0, output, '')
            ) as query, patch.object(Engine, 'snapshot', return_value={'apps': [portable, native]}), patch.object(
                Engine, 'refresh'
            ) as refresh, patch.object(Engine, 'install_many') as install, contextlib.redirect_stdout(io.StringIO()):
                for enabled in (False, True):
                    if enabled:
                        marker.touch()
                    else:
                        marker.unlink(missing_ok=True)
                    with self.assertRaises(SystemExit) as result:
                        runpy.run_path(str(ROOT / 'launchcraft-ctl'), run_name='__main__')
                    self.assertEqual(result.exception.code, 0)
                    if not enabled:
                        query.assert_not_called()
                if upgraded:
                    refresh.assert_called_once_with([portable])
                    install.assert_called_once_with(['portable'])
                else:
                    refresh.assert_not_called()
                    install.assert_not_called()
        self.assertEqual(json.loads(path.read_text()), {'curl': ['2']})
