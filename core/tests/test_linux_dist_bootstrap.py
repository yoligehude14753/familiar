import asyncio
import hashlib
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import make_mocked_request

from pam.entry.release_http import ReleaseHttp, ota_manifest_entry
from pam.datalife import selfupdate


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/install_core.sh'
BASE = 'https://dist.example.invalid/packages'
PINNED = {'Accept': 'application/vnd.familiar.pinned-installer'}


def served_response(config_dir, **headers):
    handler = ReleaseHttp(SimpleNamespace(cfg=SimpleNamespace(data_dir=config_dir)))
    request = make_mocked_request('GET', '/install', headers={'Host': 'untrusted.invalid', **headers})
    return asyncio.run(handler.h_install_script(request))


def served(config_dir, **headers):
    return served_response(config_dir, **headers).body


@pytest.mark.parametrize('profile', ['open', 'official-cn', 'official-global'])
@pytest.mark.parametrize('update', [False, True])
@pytest.mark.parametrize('override', ['', 'https://override.example.invalid'])
def test_manifest_before_package_seed(tmp_path, update, override, profile, monkeypatch):
    channel = "src" if profile == "open" else profile
    monkeypatch.setattr(selfupdate, "core_update_identity", lambda: (profile, channel))
    publisher = tmp_path / 'publisher'
    publisher.mkdir()
    config = f'PAM_DIST_URL={BASE}\nPAM_RELAY_JOIN_TOKEN=never-publish-this\n'
    (publisher / 'familiar.env').write_text(config)
    repo = tmp_path / 'pam-own'
    existing_config = tmp_path / '.pam-own' / 'config.toml'
    existing_settings = '[feed]\ninclude_machine_status = false\n'
    if update:
        (repo / 'core').mkdir(parents=True)
        (repo / 'core/familiar.env').write_text(config)
        (repo / 'core/BUILD_INFO.json').write_text(json.dumps({'profile_id': profile, 'core_update_channel': channel}))
        existing_config.parent.mkdir()
        existing_config.write_text(existing_settings)
    body = SCRIPT.read_bytes() if update else served(publisher)
    assert b'never-publish-this' not in body and b'untrusted.invalid' not in body
    installer = tmp_path / 'install.sh'
    installer.write_bytes(body)
    digest = hashlib.sha256(b'not an archive').hexdigest()
    archive_path = f'/v1/app/i/{digest[:16]}/core-src.zip'
    (tmp_path / 'manifest').write_text(json.dumps({'sha256': digest, 'url': archive_path}))
    curl_stub = r'''url="${!#}"
echo "$url" >> "$HOME/requests"
while [ "$1" != -o ]; do shift; done
case "$url" in
  */manifest\?*) cp "$HOME/manifest" "$2"; echo 200;;
  *) echo 404;;
esac'''
    for name, stub in {'curl': curl_stub,
                       'sudo': 'exit 1', 'uv': 'echo test', 'df': 'printf "header\\ndisk 1 1 9000000\\n"'}.items():
        executable = tmp_path / name
        executable.write_text('#!/bin/bash\n' + stub + '\n')
        executable.chmod(0o755)
    result = subprocess.run(['bash', str(installer), '--no-systemd', '--port', '18820',
                             *(['--update'] if update else [])], capture_output=True, text=True,
                            env={'HOME': str(tmp_path), 'PATH': f'{tmp_path}:{os.defpath}', 'PAM_MIRROR': 'off',
                                 'PAM_SITE_URL': override})
    requests = tmp_path / 'requests'
    assert requests.exists(), result.stdout + result.stderr
    base = override + '/v1/app' if override else BASE
    assert requests.read_text().splitlines() == [base + '/manifest?platform=core&channel=' + channel,
                                                (override or 'https://dist.example.invalid') + archive_path]
    assert result.returncode != 0  # synthetic 404, no archive installed
    if update:
        assert existing_config.read_text() == existing_settings
        assert not (tmp_path / '.pam-own/familiar.env').exists()


def test_no_public_source_or_pinned_client_gets_original_bytes(tmp_path):
    assert served(tmp_path) == SCRIPT.read_bytes()
    (tmp_path / 'familiar.env').write_text(f'PAM_DIST_URL={BASE}\n')
    assert served(tmp_path, **PINNED) == SCRIPT.read_bytes()


def test_official_pinned_installer_returns_original_bytes_with_identity_headers(tmp_path, monkeypatch):
    """正式档：200 + 原样脚本字节 + 身份头。字节一个都不能改（npx 按 cli/data/install_core.sh.sha256 校验，
    test_install_script_pin.py 守着），配置档和渠道放在头上，由 CLI 读出来后作为 --profile / --core-channel 交给脚本。"""
    monkeypatch.setattr(selfupdate, 'core_update_identity', lambda: ('official-cn', 'official-cn'))
    response = served_response(tmp_path, **PINNED)
    assert response.status == 200
    assert response.body == SCRIPT.read_bytes()  # ⑤ 和落盘那份逐字节相同：没有注入 BOOTSTRAP_PROFILE / DIST_URL
    assert b'BOOTSTRAP_PROFILE=""' in response.body  # 还是进来时那份，没被替换
    assert response.headers['X-Familiar-Profile'] == 'official-cn'
    assert response.headers['X-Familiar-Core-Channel'] == 'official-cn'
    assert response.headers['Vary'] == 'Accept'


def test_open_pinned_installer_is_unchanged(tmp_path, monkeypatch):
    """开源档行为不变：原样字节；头是 open / src，CLI 见到 open 不加任何正式档参数。"""
    monkeypatch.setattr(selfupdate, 'core_update_identity', lambda: ('open', 'src'))
    response = served_response(tmp_path, **PINNED)
    assert response.status == 200
    assert response.body == SCRIPT.read_bytes()
    assert response.headers['X-Familiar-Profile'] == 'open'
    assert response.headers['X-Familiar-Core-Channel'] == 'src'


def test_pinned_installer_without_update_channel_still_409(tmp_path, monkeypatch):
    """渠道为空：仍是 409 update_channel_missing（这条语义不变），不发身份头。
    CLI 收到 409 判致命直接抛，绝不回退随包脚本（随包那份会装成 open/src）。"""
    monkeypatch.setattr(selfupdate, 'core_update_identity', lambda: ('official-cn', ''))
    response = served_response(tmp_path, **PINNED)
    assert response.status == 409
    assert json.loads(response.body)['error']['code'] == 'update_channel_missing'
    assert 'X-Familiar-Profile' not in response.headers


def test_install_script_and_its_pin_are_unchanged():
    """安装脚本字节一个都不改：Disk 上那份和 CLI 随包的那份、以及它的 sha256 白名单必须还是同一个（⑤）。"""
    pin = Path(__file__).resolve().parents[2] / 'cli' / 'data' / 'install_core.sh.sha256'
    assert hashlib.sha256(SCRIPT.read_bytes()).hexdigest() in pin.read_text().split()


DAILY = {'version': '0.1.0+7', 'build': 7, 'file': 'android-cn.apk', 'sha256': 'b' * 64, 'size': 10}
OFFICIAL = {'version': '0.1.0+471800', 'build': 471800, 'file': 'android-official-cn.apk', 'sha256': 'a' * 64, 'size': 12}


def manifest_body(config_dir, platform, channel):
    handler = ReleaseHttp(SimpleNamespace(cfg=SimpleNamespace(data_dir=config_dir)))
    request = make_mocked_request('GET', f'/v1/app/manifest?platform={platform}&channel={channel}')
    response = asyncio.run(handler.h_app_manifest(request))
    assert response.status == 200, response.body
    return json.loads(response.body)


def test_official_ota_manifest_is_merged_over_the_daily_one(tmp_path):
    """正式版走独立清单 dist/ota-manifest-official.json：读的时候先主清单、再按同名键用正式清单覆盖（正式优先）。
    日常清单一个字节都不动，日常发版整份重写也不会冲掉正式档的条目。"""
    dist = tmp_path / 'dist'
    dist.mkdir()
    stale = {**OFFICIAL, 'version': 'stale', 'build': 1}  # 主清单里万一留了同名的旧值：不读它
    (dist / 'ota-manifest.json').write_text(json.dumps({'android-cn': DAILY, 'android-official-cn': stale}))
    (dist / 'ota-manifest-official.json').write_text(json.dumps({'android-official-cn': OFFICIAL}))
    daily = manifest_body(tmp_path, 'android', 'cn')
    assert (daily['version'], daily['build'], daily['sha256']) == (DAILY['version'], DAILY['build'], DAILY['sha256'])
    official = manifest_body(tmp_path, 'android', 'official-cn')
    assert (official['version'], official['build'], official['sha256']) == (OFFICIAL['version'], OFFICIAL['build'], OFFICIAL['sha256'])
    assert official['url'] == '/v1/app/' + OFFICIAL['file']  # dist 里没有这个包：退回文件名地址（内容寻址要求 sha 对得上）
    # 独立清单不存在：与以前只有主清单时完全一样（正式键只能来自主清单）
    (dist / 'ota-manifest-official.json').unlink()
    assert ota_manifest_entry(dist, 'android-official-cn') == stale
    assert ota_manifest_entry(dist, 'android-cn') == DAILY
    assert ota_manifest_entry(dist, 'core-official-cn') is None
    assert ota_manifest_entry(tmp_path / 'nope', 'android-cn') is None


@pytest.mark.parametrize('platform,channel,key,filename', [
    ('linux', 'zh', 'linux-zh', 'linux-zh.AppImage'),
    ('linux', 'en', 'linux-en', 'linux-en.AppImage'),
    ('linux-deb', 'zh', 'linux-deb-zh', 'linux-zh.deb'),
    ('linux-deb', 'en', 'linux-deb-en', 'linux-en.deb'),
])
def test_linux_ota_manifest_uses_exact_platform_channel_key(tmp_path, platform, channel, key, filename):
    """AppImage 走 platform=linux，deb 走 platform=linux-deb：各自只认自己的键与文件，互不串台。"""
    dist = tmp_path / 'dist'
    dist.mkdir()
    content = f'{platform}-{channel}'.encode()
    (dist / filename).write_bytes(content)
    sha = hashlib.sha256(content).hexdigest()
    (dist / 'ota-manifest.json').write_text(json.dumps({
        key: {'version': '0.6.4.1+641', 'build': 641, 'file': filename, 'sha256': sha, 'size': len(content)},
    }))
    body = manifest_body(tmp_path, platform, channel)
    assert body['build'] == 641 and body['sha256'] == sha and body['size'] == len(content)
    assert body['url'] == f'/v1/app/i/{sha[:16]}/{filename}'


def test_old_official_installer_stops_before_download(tmp_path):
    repo = tmp_path / 'pam-own/core'
    repo.mkdir(parents=True)
    (repo / 'BUILD_INFO.json').write_text(json.dumps({'profile_id': 'official-cn'}))
    result = subprocess.run(['bash', str(SCRIPT), '--dry-run', '--no-systemd'], capture_output=True, text=True,
                            env={'HOME': str(tmp_path), 'PATH': os.defpath})
    assert result.returncode != 0
    assert '桌面安装包升级' in result.stderr
    assert 'STEP:start:download' not in result.stdout


@pytest.mark.parametrize('download_profile', ['open', 'official-global'])
def test_installer_rejects_cross_profile_archive_before_replacing(tmp_path, download_profile):
    import zipfile

    repo = tmp_path / 'pam-own'
    (repo / 'core').mkdir(parents=True)
    (repo / 'core/pyproject.toml').write_text('old installation')
    (repo / 'core/BUILD_INFO.json').write_text(json.dumps({'profile_id': 'official-cn', 'core_update_channel': 'official-cn'}))
    data = tmp_path / '.pam-own'
    data.mkdir()
    (data / 'config.toml').write_text('[gateway]\nport=18820\n')
    (data / 'familiar.env').write_text(f'PAM_DIST_URL={BASE}\n')
    archive = tmp_path / 'package.zip'
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('core/pyproject.toml', 'wrong installation')
        z.writestr('core/BUILD_INFO.json', json.dumps({'profile_id': download_profile,
                     'core_update_channel': 'src' if download_profile == 'open' else download_profile}))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (tmp_path / 'manifest').write_text(json.dumps({'sha256': digest, 'url': '/v1/app/package.zip'}))
    stub = '''url="${!#}"
echo "$url" >> "$HOME/requests"
while [ "$1" != -o ]; do shift; done
case "$url" in
  */manifest\\?*) cp "$HOME/manifest" "$2";;
  *) cp "$HOME/package.zip" "$2";;
esac
echo 200'''
    for name, body in {'curl': stub, 'sudo': 'exit 1', 'uv': 'echo test',
                       'df': 'printf "header\\ndisk 1 1 9000000\\n"'}.items():
        executable = tmp_path / name
        executable.write_text('#!/bin/bash\n' + body + '\n')
        executable.chmod(0o755)
    result = subprocess.run(['bash', str(SCRIPT), '--update', '--no-systemd', '--port', '18820'],
                            capture_output=True, text=True,
                            env={'HOME': str(tmp_path), 'PATH': f'{tmp_path}:{os.defpath}', 'PAM_MIRROR': 'off'})
    assert result.returncode != 0
    assert '配置档或更新渠道不匹配' in result.stdout + result.stderr
    assert (repo / 'core/pyproject.toml').read_text() == 'old installation'
    assert not (tmp_path / 'pam-own.old').exists()
    assert not (tmp_path / 'pam-own.new').exists()
    assert 'channel=src' not in (tmp_path / 'requests').read_text()


@pytest.mark.parametrize('profile', ['internal', 'parallel', 'official-cn'])
@pytest.mark.parametrize('update', [False, True])
def test_local_source_install_does_not_require_download_channel(tmp_path, profile, update):
    repo = tmp_path / 'local-source'
    (repo / 'core').mkdir(parents=True)
    (repo / 'core/pyproject.toml').write_text('[project]\nname="local"\n')
    (repo / 'core/BUILD_INFO.json').write_text(json.dumps({'profile_id': profile, 'core_update_channel': ''}))
    if update:
        (tmp_path / '.pam-own').mkdir()
        (tmp_path / '.pam-own/config.toml').write_text('[gateway]\nport=18820\n')
    for name, body in {'df': 'printf "header\\ndisk 1 1 9000000\\n"', 'sudo': 'exit 1',
                       'curl': 'echo unexpected-request >> "$HOME/requests"; exit 1'}.items():
        executable = tmp_path / name
        executable.write_text('#!/bin/bash\n' + body + '\n')
        executable.chmod(0o755)
    result = subprocess.run(['bash', str(SCRIPT), '--local-src', str(repo), '--dry-run', '--no-systemd',
                             '--no-relay', '--port', '18820', *(['--update'] if update else [])],
                            capture_output=True, text=True,
                            env={'HOME': str(tmp_path), 'PATH': f'{tmp_path}:{os.defpath}', 'PAM_MIRROR': 'off'}, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert '--local-src：直接用，不下载' in result.stdout
    assert '/manifest?platform=core' not in result.stdout
    assert not (tmp_path / 'requests').exists()
    assert not (tmp_path / '.pam-own/install.json').exists()  # dry-run keeps the fixture unchanged
