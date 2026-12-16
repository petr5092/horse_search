"""Create and migrate the isolated local presentation profile; never contact S3."""
import asyncio
import argparse
import os
from pathlib import Path
import secrets
import subprocess
import sys
from uuid import UUID, uuid5

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / '.mvp-data'
PROFILE = ROOT / '.env.mvp'
PASSWORD_FILE = DATA / 'demo-password.txt'
# The old horse project is intentionally left untouched on existing profiles.
LEGACY_PROJECT_ID = '749d6f82-7206-4c59-a4e8-e7100b8e75a1'
CATTLE_PROJECT_ID = '539318f7-6011-5237-a766-769fa7deb067'
PROJECT_ID = CATTLE_PROJECT_ID
PROJECT_NAME = 'КРС — кадры видеозаписи'
SCHEMA_ID = str(uuid5(UUID(PROJECT_ID), 'cattle-schema'))


def select_profile(isolated_local=False):
    global DATA, PROFILE, PASSWORD_FILE
    DATA = ROOT / '.mvp-data' / 'studio-local' if isolated_local else ROOT / '.mvp-data'
    PROFILE = DATA / '.env' if isolated_local else ROOT / '.env.mvp'
    PASSWORD_FILE = DATA / 'demo-password.txt'


def isolated_values():
    return {
        'MVP_ENABLED': 'true', 'MVP_STORAGE': 'local',
        'MVP_DATA_DIR': str(DATA / 'objects'),
        'DATABASE_URL': f'sqlite+aiosqlite:///{DATA / "mvp.db"}',
        'MIGRATION_DATABASE_URL': f'sqlite+aiosqlite:///{DATA / "mvp.db"}',
        'API_CORS_ORIGINS': '["http://127.0.0.1:8011","http://localhost:8011"]',
        'AUTO_CREATE_TABLES': 'false', 'ENFORCE_MIGRATIONS': 'true',
        'S3_ENDPOINT_URL': 'http://127.0.0.1:9', 'S3_BUCKET': 'disabled-local-only',
        'S3_ACCESS_KEY_ID': '', 'S3_SECRET_ACCESS_KEY': '', 'S3_SESSION_TOKEN': '',
        'GO_SERVICE_URL': 'http://127.0.0.1:9', 'GO_SERVICE_TOKEN': '',
    }


def load_isolated_profile():
    from dotenv import dotenv_values
    check_isolated_paths()
    if not PROFILE.is_file() or PROFILE.stat().st_size > 16384:
        raise RuntimeError('Missing or oversized isolated profile; run setup --isolated-local')
    values = dotenv_values(PROFILE, interpolate=False)
    expected = isolated_values()
    if set(values) != set(expected) | {'SECRET_KEY'} or any(values.get(k) != v for k, v in expected.items()):
        raise RuntimeError('Refusing altered isolated profile: local SQLite/objects and disabled external services required')
    secret = values.get('SECRET_KEY') or ''
    if len(secret) < 48 or not all(c.isalnum() or c in '-_' for c in secret):
        raise RuntimeError('Invalid isolated profile signing key')
    # Do not inherit credentials, Settings overrides or another profile from the shell.
    preserved = {k: v for k, v in os.environ.items() if k in {'PATH', 'HOME', 'TMPDIR', 'LANG', 'LC_ALL', 'VIRTUAL_ENV'}}
    os.environ.clear()
    os.environ.update(preserved)
    os.environ.update(values)
    os.environ['HORSE_ENV_FILE'] = str(PROFILE)
    return values


def check_isolated_paths():
    for path in (ROOT / '.mvp-data', DATA, PROFILE, PASSWORD_FILE, DATA / 'objects', DATA / 'mvp.db'):
        if path.is_symlink():
            raise RuntimeError('Refusing symlinked isolated profile/data paths')


def private_write(path, content):
    # Exclusive creation avoids changing an existing profile or credential.
    descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'w') as stream:
        stream.write(content)


def prepare(isolated_local=False):
    from dotenv import dotenv_values
    if isolated_local:
        check_isolated_paths()
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    (DATA / 'objects').mkdir(mode=0o700, exist_ok=True)
    if not PROFILE.exists():
        if isolated_local:
            values = dict(isolated_values(), SECRET_KEY=secrets.token_urlsafe(48))
            private_write(PROFILE, '\n'.join(f'{key}={value!r}' for key, value in values.items()) + '\n')
        else:
            private_write(PROFILE, '\n'.join([
            '# Isolated presentation profile. Do not commit this file.',
            'MVP_ENABLED=true', 'MVP_STORAGE=local',
            f'MVP_DATA_DIR="{DATA / "objects"}"',
            f'DATABASE_URL="sqlite+aiosqlite:///{DATA / "mvp.db"}"',
            f'SECRET_KEY={secrets.token_urlsafe(48)}',
            'API_CORS_ORIGINS=["http://127.0.0.1:8000","http://localhost:8000"]',
            'AUTO_CREATE_TABLES=false', 'ENFORCE_MIGRATIONS=true',
            'S3_ACCESS_KEY_ID=', 'S3_SECRET_ACCESS_KEY=', 'S3_SESSION_TOKEN=', '',
            ]))
    PROFILE.chmod(0o600)
    values = load_isolated_profile() if isolated_local else dotenv_values(PROFILE)
    # Force the isolated DB even when a shell or edited profile points elsewhere.
    expected = f'sqlite+aiosqlite:///{DATA / "mvp.db"}'
    if values.get('DATABASE_URL') != expected or values.get('MIGRATION_DATABASE_URL') not in (None, '', expected):
        raise RuntimeError('Refusing setup: .env.mvp must point only to .mvp-data/mvp.db')
    if str(values.get('MVP_ENABLED', '')).lower() != 'true':
        raise RuntimeError('Refusing setup: MVP_ENABLED=true is required in .env.mvp')
    # Settings normally prefers environment variables; the explicit profile wins here.
    os.environ.update({key: value for key, value in values.items() if value is not None})
    os.environ['HORSE_ENV_FILE'] = str(PROFILE)
    os.environ['DATABASE_URL'] = expected
    os.environ['MIGRATION_DATABASE_URL'] = expected
    if PASSWORD_FILE.exists():
        password = PASSWORD_FILE.read_text().strip()
        selected = os.environ.get('MVP_DEMO_PASSWORD')
        if selected and selected != password:
            raise RuntimeError('Demo password already exists; setup never resets credentials')
    else:
        password = os.environ.get('MVP_DEMO_PASSWORD') or secrets.token_urlsafe(24)
        if len(password) < 12 or len(password.encode('utf-8')) > 72 or any(c in password for c in '\r\n'):
            raise RuntimeError('MVP_DEMO_PASSWORD must be 12–72 UTF-8 bytes without line breaks')
        private_write(PASSWORD_FILE, password + '\n')
    PASSWORD_FILE.chmod(0o600)
    return password


async def bootstrap(password):
    from sqlalchemy import select
    from app.database import async_session_maker, engine
    from app.users.auth import get_password_hash, verify_password
    from app.users.models import Users, UserRole
    from app.projects.models import Project, ProjectMember, LabelSchemaVersion

    def expect(row, values, what):
        if row is not None and any(getattr(row, key) != value for key, value in values.items()):
            raise RuntimeError(f'Conflicting {what}; refusing to change existing data')

    try:
        async with async_session_maker() as session, session.begin():
            users = {}
            # Validate all existing identities before inserting anything.
            for role in ('admin', 'annotator', 'reviewer'):
                email = f'{role}@demo.example'
                user = await session.scalar(select(Users).where(Users.email == email))
                expect(user, {'role': UserRole(role), 'is_active': True, 'full_name': f'Demo {role}'}, 'demo account')
                if user is not None and not verify_password(password, user.hashed_password):
                    raise RuntimeError('Conflicting demo account password; refusing to reset it')
                users[role] = user
            project = await session.get(Project, PROJECT_ID)
            values = dict(name=PROJECT_NAME, state='active', label_schema_id=SCHEMA_ID, current_label_schema_version=1)
            # Existing projects may have been renamed, archived or configured via UI.
            # Bootstrap never rewrites those settings or schema versions.
            expect(project, {'label_schema_id': SCHEMA_ID}, 'demo project identity')
            if project is not None and project.current_label_schema_version < 1:
                raise RuntimeError('Conflicting demo schema version')
            named = await session.scalar(select(Project).where(Project.name == values['name'], Project.id != PROJECT_ID))
            if project is None and named is not None:
                raise RuntimeError('Conflicting demo project name; refusing to create a duplicate')
            schema = await session.get(LabelSchemaVersion, (SCHEMA_ID, 1))
            schema_values = dict(project_id=PROJECT_ID, labels=[{'id': 'cattle', 'name': 'КРС'}])
            expect(schema, schema_values, 'demo schema')
            for role in ('annotator', 'reviewer'):
                if users[role] is not None:
                    member = await session.get(ProjectMember, (PROJECT_ID, users[role].id))
                    expect(member, {'role': role, 'is_active': True}, 'demo membership')
            for role, user in users.items():
                if user is None:
                    users[role] = Users(email=f'{role}@demo.example', full_name=f'Demo {role}', role=UserRole(role),
                                        is_active=True, hashed_password=get_password_hash(password))
                    session.add(users[role])
            await session.flush()
            if project is None:
                session.add(Project(id=PROJECT_ID, **values))
                await session.flush()
            if schema is None:
                session.add(LabelSchemaVersion(schema_id=SCHEMA_ID, version=1, **schema_values))
            for role in ('annotator', 'reviewer'):
                if await session.get(ProjectMember, (PROJECT_ID, users[role].id)) is None:
                    session.add(ProjectMember(project_id=PROJECT_ID, user_id=users[role].id, role=role, is_active=True))
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--isolated-local', action='store_true', help='Separate local-only profile in .mvp-data/studio-local; port 8011')
    args = parser.parse_args()
    select_profile(args.isolated_local)
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    migration = ROOT / 'app/migrations/versions/20261210_studio.py'
    if not migration.is_file():
        raise RuntimeError('MVP migration is missing; complete the implementation before setup')
    password = prepare(args.isolated_local)
    subprocess.run([sys.executable, '-m', 'alembic', 'upgrade', 'head'], cwd=ROOT, env=os.environ.copy(), check=True)
    asyncio.run(bootstrap(password))
    print(f'MVP ready: http://127.0.0.1:{8011 if args.isolated_local else 8000}/studio/')
    print('Demo logins: admin@demo.example, annotator@demo.example, reviewer@demo.example')
    print(f'Demo project: {PROJECT_NAME} ({PROJECT_ID})')
    print(f'Credentials are stored locally in {PASSWORD_FILE.relative_to(ROOT)} (0600).')


if __name__ == '__main__':
    main()
