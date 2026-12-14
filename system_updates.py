"""Per-user Launcher updates following Linux package upgrades."""
import json
import os
from pathlib import Path
import shutil
import sys


OMARCHY_UPDATE_ENABLED = Path('.local/share/launchcraft/omarchy-update.enabled')
SYSTEM_UPDATE_ENABLED = Path('.local/share/launchcraft/system-update.enabled')
UPDATE_UNIT = 'armin-launcher-system-update'
PACKAGE_QUERIES = {
    'pacman': ['pacman', '-Q'],
    'APT': ['dpkg-query', '-W', '-f=${binary:Package}\t${Version}\t${db:Status-Status}\n'],
    'RPM': ['rpm', '-qa', '--qf', '%{NAME}.%{ARCH}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\n'],
}


def update_manager(home, platform):
    if not sys.platform.startswith('linux'):
        return None
    if (home / '.config/omarchy').is_dir() or Path('/usr/share/omarchy').is_dir():
        return 'Omarchy'
    if not Path('/run/systemd/system').is_dir() or not shutil.which('systemctl'):
        return None
    preferred = {'arch': 'pacman', 'debian': 'APT', 'fedora': 'RPM'}.get(platform)
    managers = [preferred] if preferred else PACKAGE_QUERIES
    return next((manager for manager in managers if shutil.which(PACKAGE_QUERIES[manager][0])), None)


def update_marker(home, manager):
    return home / (OMARCHY_UPDATE_ENABLED if manager == 'Omarchy' else SYSTEM_UPDATE_ENABLED)


def package_versions(engine, manager):
    result = engine.command(PACKAGE_QUERIES[manager], timeout=6)
    if result.returncode:
        raise ValueError(f'Could not read installed {manager} packages: {result.stderr.strip()}')
    versions = {}
    for line in result.stdout.splitlines():
        fields = line.split()
        if manager == 'APT':
            if len(fields) != 3 or fields[2] in ('not-installed', 'config-files'):
                continue
            fields = fields[:2]
        if len(fields) == 2:
            name, version = fields
            versions.setdefault(name, set()).add(version)
    return {name: sorted(items) for name, items in versions.items()}


def versions_path(engine):
    return engine.data / 'system-package-versions.json'


def package_upgrade_seen(previous, current):
    return any(set(versions) - set(previous[name])
               for name, versions in current.items() if name in previous)


def enable_update_timer(engine):
    config = Path(os.environ.get('XDG_CONFIG_HOME') or engine.home / '.config')
    unit_dir = config / 'systemd/user'
    unit_dir.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, str(Path(__file__).with_name('launchcraft-ctl')),
            '--catalog', str(engine.catalog.path), 'update-installed', '--after-system-update']
    command = ' '.join(json.dumps(arg, ensure_ascii=False).replace('%', '%%').replace('$', '$$')
                       for arg in argv)
    (unit_dir / f'{UPDATE_UNIT}.service').write_text(
        '[Unit]\nDescription=Update Armin Launcher apps after Linux package upgrades\n'
        f'ConditionPathExists=%h/{SYSTEM_UPDATE_ENABLED.as_posix()}\n\n'
        f'[Service]\nType=oneshot\nExecStart={command}\n')
    (unit_dir / f'{UPDATE_UNIT}.timer').write_text(
        '[Unit]\nDescription=Check for Linux package upgrades for Armin Launcher\n\n'
        '[Timer]\nOnCalendar=*:0/5\nPersistent=true\n\n[Install]\nWantedBy=timers.target\n')
    for args in (['daemon-reload'], ['enable', '--now', f'{UPDATE_UNIT}.timer']):
        result = engine.command(['systemctl', '--user', *args], timeout=6)
        if result.returncode:
            raise ValueError(f'Could not start the Launcher update timer: {result.stderr.strip()}')
