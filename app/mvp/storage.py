"""Immutable UUID object keys; demo bytes never live below static/."""
import io
from pathlib import Path
from functools import wraps
from botocore.exceptions import BotoCoreError, ClientError
from uuid import uuid4
from PIL import Image, ImageOps, UnidentifiedImageError
from fastapi import HTTPException
from app.config import settings

MAX_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 25_000_000


def normalize(data):
    if not data or len(data) > MAX_BYTES:
        raise HTTPException(422, 'Each image must be between 1 byte and 10 MiB')
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in {'JPEG', 'PNG'} or image.width * image.height > MAX_PIXELS:
                raise ValueError('Only JPEG/PNG up to 25 megapixels are supported')
            image.load()
            image = ImageOps.exif_transpose(image)
            if image.mode in {'RGBA', 'LA'} or 'transparency' in image.info:
                rgba = image.convert('RGBA')
                rgb = Image.new('RGB', rgba.size, 'white')
                rgb.paste(rgba, mask=rgba.getchannel('A'))
            else:
                rgb = image.convert('RGB')
            scale = min(640 / rgb.width, 640 / rgb.height)
            rgb = rgb.resize((max(1, round(rgb.width * scale)), max(1, round(rgb.height * scale))), Image.Resampling.LANCZOS)
            canvas = Image.new('RGB', (640, 640), (114, 114, 114))
            canvas.paste(rgb, ((640-rgb.width)//2, (640-rgb.height)//2))
            output = io.BytesIO()
            canvas.save(output, format='JPEG', quality=95)
            return output.getvalue()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, 'Invalid JPEG/PNG image') from exc


def backend():
    value = settings.MVP_STORAGE
    if value not in {'local', 's3'}:
        raise HTTPException(503, 'MVP_STORAGE must be local or s3')
    return value


def local_path(key):
    # Keys are generated here, never accepted from a request.
    if '/' in key or '\\' in key or '..' in key:
        raise ValueError('Invalid object key')
    root = Path(settings.MVP_DATA_DIR).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root / key


def storage_errors(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (OSError, BotoCoreError, ClientError) as exc:
            raise HTTPException(503, "MVP image storage is unavailable") from exc
    return wrapped


@storage_errors
def put(data, kind, selected):
    key = f'{uuid4()}.{kind}'
    if selected == 'local':
        with local_path(key).open('xb') as file:
            file.write(data)
    else:
        from app.files.storage import get_storage
        storage = get_storage()
        storage.client.put_object(Bucket=storage.bucket, Key='mvp/'+key, Body=data,
                                  ContentType='image/jpeg' if kind == 'jpg' else 'application/octet-stream',
                                  IfNoneMatch='*')
    return key


@storage_errors
def read(key, selected):
    if selected == 'local':
        return local_path(key).read_bytes()
    from app.files.storage import get_storage
    storage = get_storage()
    body = storage.client.get_object(Bucket=storage.bucket, Key='mvp/'+key)['Body']
    try:
        return body.read()
    finally:
        body.close()
