"""Import a JPEG/PNG image ZIP through the loopback MVP HTTP API.

No profile, environment credentials, remote URLs, redirects or proxies are used.
Use --list-targets to discover project/member IDs. Re-run the same import command
following interruption: server-side import keys preserve existing annotations.
"""
import argparse
from dataclasses import dataclass
import getpass
import hashlib
import io
import ipaddress
import json
from pathlib import Path, PurePosixPath
import stat
import struct
import sys
from urllib.parse import urlsplit
from uuid import UUID
from zipfile import ZipFile, ZIP_STORED, ZIP_DEFLATED

import httpx
from PIL import Image

MAX_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 2 * 1024 ** 3
MAX_MEMBERS = 10000
MAX_ARCHIVE_BYTES = 2 * 1024 ** 3
MAX_DIRECTORY_BYTES = 16 * 1024 * 1024
MAX_PIXELS = 25_000_000


@dataclass(frozen=True)
class Frame:
    member: str
    name: str
    sha256: str
    width: int
    height: int
    mime: str


def local_url(value):
    parsed = urlsplit(value)
    if parsed.scheme != 'http' or parsed.username or parsed.password or parsed.path not in ('', '/') or parsed.query or parsed.fragment:
        raise ValueError('URL must be an explicit loopback HTTP origin without credentials/path/query')
    host = parsed.hostname
    if host == 'localhost':
        host = '127.0.0.1'  # Do not resolve DNS or rely on hosts configuration.
    try:
        address = ipaddress.ip_address(host)
        port = parsed.port
    except (ValueError, TypeError):
        raise ValueError('Only loopback literal addresses or localhost are permitted') from None
    if not address.is_loopback or port is None:
        raise ValueError('An explicit loopback port is required')
    return f'http://[{host}]:{port}' if address.version == 6 else f'http://{host}:{port}'


def read_member(archive, member):
    with archive.open(member) as stream:
        data = stream.read(MAX_BYTES + 1)
    if not data or len(data) > MAX_BYTES or len(data) != archive.getinfo(member).file_size:
        raise ValueError('Invalid or oversized archive member')
    return data


def open_archive(path):
    # Bound central-directory allocation before ZipFile constructs ZipInfo objects.
    # This importer deliberately rejects ZIP64/multi-volume archives.
    stream = path.open('rb')
    try:
        size = stream.seek(0, 2)
        if not 22 <= size <= MAX_ARCHIVE_BYTES:
            raise ValueError('Archive size outside limits')
        stream.seek(max(0, size - 65557))
        tail = stream.read(65557)
        offset = tail.rfind(b'PK\x05\x06')
        if offset < 0 or len(tail) - offset < 22:
            raise ValueError('Missing ZIP directory')
        _, disk, directory_disk, disk_count, count, directory_bytes, directory_offset, comment_bytes = struct.unpack('<4s4H2LH', tail[offset:offset + 22])
        end_offset = size - len(tail) + offset
        if (disk or directory_disk or disk_count != count or not 1 <= count <= MAX_MEMBERS
                or directory_bytes > MAX_DIRECTORY_BYTES or directory_offset + directory_bytes != end_offset
                or len(tail) - offset != 22 + comment_bytes):
            raise ValueError('Unsupported or oversized ZIP directory')
        stream.seek(0)
        archive = ZipFile(stream)
        # ZipFile does not own caller-provided streams; retain and explicitly close.
        return archive, stream
    except BaseException:
        stream.close()
        raise


def inspect_archive(archive):
    infos = archive.infolist()
    if not infos or len(infos) > MAX_MEMBERS:
        raise ValueError('Archive must contain 1–10000 members')
    seen_paths, seen_names = set(), set()
    frames = []
    total = 0
    for info in infos:
        path = PurePosixPath(info.filename)
        mode = info.external_attr >> 16
        if (info.filename != info.orig_filename or '\\' in info.filename or info.filename.startswith('/')
                or any(part in ('', '.', '..') for part in info.filename.rstrip('/').split('/'))
                or any(ord(c) < 32 for c in info.filename) or ':' in info.filename
                or info.filename in seen_paths or len(info.filename) > 1024
                or (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR))
                or info.flag_bits & 1 or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)):
            raise ValueError('Unsafe, duplicate, encrypted or unsupported archive member')
        seen_paths.add(info.filename)
        if info.is_dir():
            if info.file_size:
                raise ValueError('Nonempty directory entry')
            continue
        if stat.S_IFMT(mode) == stat.S_IFDIR:
            raise ValueError('Inconsistent archive entry type')
        if path.suffix.lower() not in {'.jpg', '.jpeg', '.png'} or len(path.name) > 255:
            raise ValueError('Expected JPEG/PNG images with names up to 255 characters')
        if path.name.casefold() in seen_names:
            raise ValueError('Duplicate frame filename')
        seen_names.add(path.name.casefold())
        total += info.file_size
        if not 0 < info.file_size <= MAX_BYTES or total > MAX_TOTAL_BYTES or info.compress_size <= 0:
            raise ValueError('Archive decompressed size exceeds limits')
        data = read_member(archive, info.filename)
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in {'JPEG', 'PNG'} or image.width * image.height > MAX_PIXELS:
                raise ValueError('Expected JPEG/PNG images up to 25 megapixels')
            expected_format = 'PNG' if path.suffix.lower() == '.png' else 'JPEG'
            if image.format != expected_format:
                raise ValueError('Image format does not match filename extension')
            width, height = image.size
            if image.getexif().get(274, 1) in {5, 6, 7, 8}:
                width, height = height, width
            mime = 'image/png' if image.format == 'PNG' else 'image/jpeg'
            image.load()
        frames.append(Frame(info.filename, path.name, hashlib.sha256(data).hexdigest(), width, height, mime))
    if not frames:
        raise ValueError('No JPEG/PNG frames in archive')
    return sorted(frames, key=lambda frame: frame.name)


def batch_key(project_id, frames):
    # Exclude mutable titles/assignees: retries return the original task intact,
    # including work performed since the first import.
    payload = ['mvp-image-zip-v1', project_id, [(f.name, f.sha256) for f in frames]]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def checked(response):
    # Do not print server error bodies: login responses/errors can contain tokens.
    if response.status_code < 200 or response.status_code >= 300:
        raise RuntimeError(f'Local API returned HTTP {response.status_code}; stopped without modifying existing tasks. Re-run after resolving the error.')
    return response.json()


def authenticate(client, email, password):
    payload = checked(client.post('/auth/login', json={'email': email, 'password': password}))
    token = payload.get('access_token') if isinstance(payload, dict) else None
    # Never carry login cookies into mutation requests: the server intentionally
    # prefers cookie identity and requires browser Origin checks for cookie auth.
    client.cookies.clear()
    if not isinstance(token, str) or not token or len(token) > 16384 or any(c.isspace() or ord(c) < 33 or ord(c) > 126 for c in token):
        raise RuntimeError('Local login did not return a valid bearer token')
    client.headers['Authorization'] = f'Bearer {token}'


def verify_task(task, project_id, frames, key):
    if not isinstance(task, dict) or not task.get('id') or task.get('project_id') != project_id or task.get('import_key') != key:
        raise RuntimeError('API did not confirm the project and durable import key; stop and inspect before retrying')
    items = task.get('items', [])
    expected = sorted((f.name, f.width, f.height) for f in frames)
    if len(items) != len(frames) or sorted((i.get('name', ''), i.get('width'), i.get('height')) for i in items) != expected:
        raise RuntimeError('API returned unexpected frame names/count/native geometry')


def import_batches(client, archive, frames, project_id, assignee, reviewer, title_prefix):
    total = (len(frames) + 19) // 20
    task_ids = []
    for index in range(total):
        batch = frames[index * 20:(index + 1) * 20]
        key = batch_key(project_id, batch)
        files = []
        for frame in batch:
            data = read_member(archive, frame.member)
            if hashlib.sha256(data).hexdigest() != frame.sha256:
                raise ValueError('Archive changed since validation')
            files.append(('files', (frame.name, data, frame.mime)))
        response = client.post(f'/api/mvp/projects/{project_id}/tasks', data={
            'title': f'{title_prefix} · {index + 1:03d}/{total:03d}',
            'assignee_id': str(assignee), 'reviewer_id': str(reviewer), 'import_key': key,
        }, files=files)
        task = checked(response)
        verify_task(task, project_id, batch, key)
        task_ids.append(task['id'])
        print(f'{index + 1}/{total}: {len(batch)} frames; task {task["id"]}', flush=True)
    if len(set(task_ids)) != total:
        raise RuntimeError('Unexpected duplicate task IDs')
    print(f'Confirmed {len(frames)} frames across {total} tasks. Existing task work was preserved.')


def resolve_member(members, value, role):
    matches = [m for m in members if m.get('role') == role and (str(m.get('id')) == value or m.get('email') == value)]
    if len(matches) != 1:
        raise ValueError(f'Choose one active {role} using --list-targets')
    return matches[0]['id']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True, type=local_url, help='Explicit local API origin, e.g. http://127.0.0.1:8011')
    parser.add_argument('--archive', type=Path)
    parser.add_argument('--project-id', type=lambda v: str(UUID(v)))
    parser.add_argument('--list-targets', action='store_true', help='Read available project IDs and active annotator/reviewer IDs')
    parser.add_argument('--validate-only', action='store_true', help='Validate archive and chronology without any HTTP/authentication')
    parser.add_argument('--email', default='admin@demo.example')
    parser.add_argument('--assignee', default='annotator@demo.example', help='Active project annotator ID or email')
    parser.add_argument('--reviewer', default='reviewer@demo.example', help='Active project reviewer ID or email')
    parser.add_argument('--title-prefix', default='Кадры')
    parser.add_argument('--password-stdin', action='store_true', help='Read password once from stdin instead of hidden terminal prompt')
    args = parser.parse_args()
    if len(args.title_prefix) > 230 or not args.title_prefix.strip() or any(ord(c) < 32 for c in args.title_prefix):
        parser.error('Title prefix must contain 1–230 printable characters')
    if not args.list_targets and (not args.archive or (not args.validate_only and not args.project_id)):
        parser.error('Import requires --archive and explicit --project-id; validation requires --archive')
    archive = None
    archive_stream = None
    try:
        frames = None
        if args.archive:
            if not args.archive.is_file() or args.archive.stat().st_size > MAX_ARCHIVE_BYTES:
                raise ValueError('Archive missing or exceeds 2 GiB')
            archive, archive_stream = open_archive(args.archive)
            frames = inspect_archive(archive)
            dimensions = sorted({(frame.width, frame.height) for frame in frames})
            print(f'Validated {len(frames)} JPEG/PNG frames; {(len(frames) + 19) // 20} batches of up to 20; native sizes: {dimensions}.')
            print(f'Chronology: {frames[0].name} → {frames[-1].name}')
        if args.validate_only:
            return
        password = sys.stdin.readline(1024).rstrip('\r\n') if args.password_stdin else getpass.getpass('Local demo password: ')
        if not password or len(password.encode()) > 72:
            raise ValueError('Password must contain 1–72 UTF-8 bytes')
        with httpx.Client(base_url=args.url, trust_env=False, follow_redirects=False, timeout=120) as client:
            authenticate(client, args.email, password)
            password = None
            projects = checked(client.get('/api/mvp/projects'))
            if args.list_targets:
                for project in projects:
                    print(f'{project["id"]}  {project["name"]}  ({project["role"]})')
                    for member in checked(client.get(f'/api/mvp/projects/{project["id"]}/members')):
                        print(f'  {member["role"]}: {member["id"]}  {member["email"]}')
                return
            if not any(p['id'] == args.project_id and p['role'] in ('admin', 'manager') for p in projects):
                raise ValueError('Target project is unavailable or current account cannot manage it')
            members = checked(client.get(f'/api/mvp/projects/{args.project_id}/members'))
            assignee = resolve_member(members, args.assignee, 'annotator')
            reviewer = resolve_member(members, args.reviewer, 'reviewer')
            if assignee == reviewer:
                raise ValueError('Annotator and reviewer must differ')
            import_batches(client, archive, frames, args.project_id, assignee, reviewer, args.title_prefix)
    finally:
        if archive is not None:
            archive.close()
        if archive_stream is not None:
            archive_stream.close()


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, RuntimeError, httpx.HTTPError) as exc:
        # Request exceptions may carry a URL, but it has already been restricted to loopback.
        raise SystemExit(f'Import stopped: {exc}') from None
