"""Offline importer checks: no Settings/profile loading or live HTTP calls."""
import io
import stat
from zipfile import ZipFile, ZipInfo

import httpx
from PIL import Image
import pytest
from scripts.import_mvp_dataset import (
    batch_key, import_batches, inspect_archive, local_url,
)


def jpeg():
    output = io.BytesIO()
    Image.new('RGB', (640, 480), 'white').save(output, 'JPEG')
    return output.getvalue()


def archive_with(names):
    output = io.BytesIO()
    with ZipFile(output, 'w') as archive:
        for name in names:
            archive.writestr(name, jpeg())
    output.seek(0)
    return ZipFile(output)


@pytest.mark.parametrize('url', [
    'https://127.0.0.1:8000', 'http://example.org:8000',
    'http://127.0.0.1', 'http://127.0.0.1:8000/path',
    'http://user:pass@127.0.0.1:8000', 'http://127.0.0.1:8000/?x=1',
    'http://169.254.169.254:80',
])
def test_reject_remote_or_ambiguous_origins(url):
    with pytest.raises(ValueError):
        local_url(url)


def test_localhost_has_no_dns_resolution():
    assert local_url('http://localhost:8011') == 'http://127.0.0.1:8011'
    assert local_url('http://[::1]:8011') == 'http://[::1]:8011'


def test_chronology_ignores_zip_central_order_and_stable_key():
    names = ['2025-03-26T12-08-34-721Z.jpg', '2025-03-26T12-08-33-721Z.jpg']
    with archive_with(names) as archive:
        frames = inspect_archive(archive)
    with archive_with(list(reversed(names))) as archive:
        other = inspect_archive(archive)
    assert [f.name for f in frames] == sorted(names)
    assert batch_key('project', frames) == batch_key('project', other)
    assert batch_key('other-project', frames) != batch_key('project', frames)


@pytest.mark.parametrize('name', [
    '../2025-03-26T12-08-33-721Z.jpg', '/2025-03-26T12-08-33-721Z.jpg',
    'dir\\2025-03-26T12-08-33-721Z.jpg', 'readme.txt',
])
def test_reject_unsafe_members(name):
    with archive_with([name]) as archive, pytest.raises(ValueError):
        inspect_archive(archive)


def test_reject_duplicate_basename_and_symlink():
    name = '2025-03-26T12-08-33-721Z.jpg'
    with archive_with([name, 'dir/' + name]) as archive, pytest.raises(ValueError):
        inspect_archive(archive)
    data = io.BytesIO()
    with ZipFile(data, 'w') as archive:
        info = ZipInfo(name)
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, jpeg())
    data.seek(0)
    with ZipFile(data) as archive, pytest.raises(ValueError):
        inspect_archive(archive)


def test_batches_retry_same_keys_without_touching_existing_annotations():
    names = [f'2025-03-26T12-08-{i:02d}-721Z.jpg' for i in range(21)]
    stored = {}
    def respond(request):
        # httpx multipart body carries a durable per-batch key.
        body = request.read()
        marker = b'name="import_key"\r\n\r\n'
        key = body.split(marker, 1)[1].split(b'\r\n', 1)[0].decode()
        selected = frames[:20] if len(body.split(b'name="files"')) == 21 else frames[20:]
        if key not in stored:
            stored[key] = dict(id=str(len(stored)), project_id='project', import_key=key,
                               items=[dict(name=f.name, width=640, height=480, revision=3, boxes=[{'id': 'existing'}]) for f in selected])
        return httpx.Response(200, json=stored[key])
    with archive_with(names) as archive:
        frames = inspect_archive(archive)
        with httpx.Client(base_url='http://127.0.0.1:8011', transport=httpx.MockTransport(respond)) as client:
            import_batches(client, archive, frames, 'project', 1, 2, 'КРС')
            snapshot = repr(stored)
            import_batches(client, archive, frames, 'project', 1, 2, 'КРС')
    assert len(stored) == 2
    assert repr(stored) == snapshot


def test_generic_png_and_exif_dimensions():
    data = io.BytesIO()
    png = io.BytesIO()
    Image.new('RGBA', (35, 18), 'white').save(png, 'PNG')
    rotated = io.BytesIO()
    exif = Image.Exif()
    exif[274] = 6
    Image.new('RGB', (40, 30), 'white').save(rotated, 'JPEG', exif=exif)
    with ZipFile(data, 'w') as archive:
        archive.writestr('folder/', b'')
        archive.writestr('folder/b.png', png.getvalue())
        archive.writestr('folder/a.jpg', rotated.getvalue())
    data.seek(0)
    with ZipFile(data) as archive:
        frames = inspect_archive(archive)
    assert [(f.name, f.width, f.height, f.mime) for f in frames] == [
        ('a.jpg', 30, 40, 'image/jpeg'), ('b.png', 35, 18, 'image/png'),
    ]


def test_preflight_bounds_zip_directory(tmp_path):
    from scripts.import_mvp_dataset import open_archive
    target = tmp_path / 'frames.zip'
    with archive_with(['frame.jpg']) as archive:
        target.write_bytes(archive.fp.getvalue())
    archive, stream = open_archive(target)
    try:
        assert len(inspect_archive(archive)) == 1
    finally:
        archive.close()
        stream.close()
    # False directory size must fail before ZipFile attempts to allocate it.
    raw = bytearray(target.read_bytes())
    raw[-10:-6] = (32 * 1024 * 1024).to_bytes(4, 'little')
    target.write_bytes(raw)
    with pytest.raises(ValueError):
        open_archive(target)


def test_isolated_config_has_no_inherited_credentials(tmp_path, monkeypatch):
    import os
    from scripts import setup_mvp as setup
    data = tmp_path / 'studio-local'
    monkeypatch.setattr(setup, 'DATA', data)
    monkeypatch.setattr(setup, 'PROFILE', data / '.env')
    monkeypatch.setattr(setup, 'PASSWORD_FILE', data / 'demo-password.txt')
    monkeypatch.setattr(os, 'environ', {'PATH': '/usr/bin', 'S3_ACCESS_KEY_ID': 'inherited',
                                      'DATABASE_URL': 'postgresql://remote/db', 'GO_SERVICE_TOKEN': 'inherited'})
    password = setup.prepare(True)
    assert len(password) >= 12
    assert os.environ['DATABASE_URL'] == f'sqlite+aiosqlite:///{data / "mvp.db"}'
    assert os.environ['S3_ACCESS_KEY_ID'] == ''
    assert os.environ['GO_SERVICE_TOKEN'] == ''
    assert os.environ['S3_ENDPOINT_URL'] == 'http://127.0.0.1:9'
    assert os.environ['API_CORS_ORIGINS'] == '["http://127.0.0.1:8011","http://localhost:8011"]'
    assert setup.prepare(True) == password
    # Profile edits must be rejected before shell or dotenv can substitute them.
    with setup.PROFILE.open('a') as stream:
        stream.write('POSTGRES_PASSWORD=${SOME_SECRET}\n')
    with pytest.raises(RuntimeError, match='altered isolated'):
        setup.load_isolated_profile()


def test_login_uses_bearer_and_clears_cookie_before_mutation():
    from scripts.import_mvp_dataset import authenticate
    def respond(request):
        if request.url.path == '/auth/login':
            return httpx.Response(200, json={'access_token': 'local.test.token'},
                                  headers={'set-cookie': 'access_token=login-cookie; Path=/; HttpOnly'})
        assert request.headers['authorization'] == 'Bearer local.test.token'
        assert 'cookie' not in request.headers
        return httpx.Response(200, json={'ok': True})
    with httpx.Client(base_url='http://127.0.0.1:8011', transport=httpx.MockTransport(respond)) as client:
        authenticate(client, 'admin@demo.example', 'test-password')
        assert not list(client.cookies.jar)
        assert client.post('/api/mvp/projects/project/tasks').json() == {'ok': True}


@pytest.mark.parametrize('token', [None, '', 'bad\r\nheader', 42])
def test_login_rejects_missing_or_invalid_bearer_without_logging(token, capsys):
    from scripts.import_mvp_dataset import authenticate
    with httpx.Client(base_url='http://127.0.0.1:8011', transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={'access_token': token},
                                       headers={'set-cookie': 'access_token=secret; Path=/'}),
    )) as client:
        with pytest.raises(RuntimeError, match='valid bearer token'):
            authenticate(client, 'admin@demo.example', 'test-password')
        assert not list(client.cookies.jar)
        assert 'authorization' not in client.headers
    assert capsys.readouterr().out == ''
