import hashlib
import io
import json
import math
import re
from PIL import Image
from pathlib import PurePath
from typing import Literal, Optional
from uuid import UUID
from zipfile import ZipFile, ZIP_DEFLATED
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool
from app.database import get_session
from app.projects.access import get_project_access, require_manager, validate_task_assignees, get_label_schema
from app.projects.models import Project, ProjectMember
from app.users.dependencies import get_current_user
from app.users.models import Users, UserRole
from app.mvp.models import MVPTask, MVPItem, MVPRevision, MVPCommand, uid
from app.mvp import storage

router = APIRouter(prefix='/api/mvp', tags=['Python MVP'])


class Box(BaseModel):
    id: UUID
    xmin: float
    ymin: float
    xmax: float
    ymax: float
    label_id: str = Field(min_length=1, max_length=64)
    name: Optional[str] = Field(default=None, max_length=255)

    @field_validator('label_id', 'name')
    @classmethod
    def safe_text(cls,value):
        if value is not None:
            validate_text(value)
        return value

    @model_validator(mode='after')
    def bounds(self):
        if not all(math.isfinite(v) for v in [self.xmin,self.ymin,self.xmax,self.ymax]) or not (0 <= self.xmin < self.xmax and 0 <= self.ymin < self.ymax):
            raise ValueError('Boxes must have positive area with nonnegative finite coordinates')
        return self


class Command(BaseModel):
    request_id: UUID


class Annotation(Command):
    expected_revision: int = Field(ge=0)
    result: Literal['unmarked','has_objects','negative']
    boxes: list[Box] = Field(max_length=1000)

    @model_validator(mode='after')
    def consistency(self):
        if (self.result == 'has_objects') != bool(self.boxes):
            raise ValueError('has_objects requires boxes; unmarked/negative require no boxes')
        if len({box.id for box in self.boxes}) != len(self.boxes):
            raise ValueError('Box ids must be unique')
        return self


class Review(Command):
    expected_task_revision: int = Field(ge=0)
    decision: Literal['accept','return']
    comment: str = Field(default='', max_length=4000)


def fail(code, message):
    raise HTTPException(code, message)


async def task_access(session, task_id, user, write=False):
    if write:
        await session.execute(update(MVPTask).where(MVPTask.id == task_id).values(lock_version=MVPTask.lock_version+1))
    task = await session.get(MVPTask, task_id)
    if not task:
        fail(404, 'Task not found')
    access = await get_project_access(session, task.project_id, user, write=write)
    if write:
        # SQLite ignores FOR UPDATE. An actual UPDATE acquires its write lock;
        # PostgreSQL serializes this on the same row. All mutations use this gate.
        await session.refresh(task)
    return task, access


async def items_for(session, task):
    return list((await session.scalars(select(MVPItem).where(MVPItem.task_id == task.id).order_by(MVPItem.position, MVPItem.id))).all())


def permissions(task, access, user):
    edit = user.id == task.assignee_id and access.role == 'annotator' and task.status in {'in_progress','returned'}
    review = user.id == task.reviewer_id and user.id != task.assignee_id and access.role == 'reviewer' and task.status == 'submitted'
    return dict(can_edit=edit, can_submit=edit, can_review=review,
                can_export=task.status == 'accepted' and access.role in {'manager','admin'})


async def task_schema(session, task):
    return task.label_schema or await get_label_schema(session, task.project_id, 1)


def validate_text(value):
    if any(char in value for char in ('\x00','\r','\n')):
        raise ValueError('Text must not contain NUL or line breaks')
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        raise ValueError('Text must contain valid UTF-8 characters') from None
    return value


def request_text(value):
    try:
        return validate_text(value)
    except ValueError as exc:
        fail(422,str(exc))


def validate_name_template(value):
    request_text(value)
    if not value.strip() or len(value) > 255:
        fail(422, 'Object name template must contain 1–255 characters')
    if '{index}' not in value:
        fail(422, 'Object name template must include {index}')
    remainder = value.replace('{class}', '').replace('{index}', '')
    if '{' in remainder or '}' in remainder:
        fail(422, 'Only {class} and {index} template placeholders are supported')
    return value


def object_name(template, class_name, index):
    values={'class': class_name, 'index': f'{index:03d}'}
    return re.sub(r'\{(class|index)\}',lambda match:values[match.group(1)],template)


async def detail(session, task, access, user):
    return dict(id=task.id, project_id=task.project_id, title=task.title,status=task.status,
        label_schema=await task_schema(session,task),object_name_template=task.object_name_template,import_key=task.import_key,
        assignee_id=task.assignee_id,reviewer_id=task.reviewer_id,review_comment=task.review_comment,task_revision=task.lock_version,
        items=[dict(id=i.id,name=i.name,width=i.width,height=i.height,revision=i.revision,result=i.result,
                    boxes=i.boxes,image_url=f'/api/mvp/items/{i.id}/image') for i in await items_for(session,task)],
        **permissions(task,access,user))


async def replay(session, task, user, body, operation):
    payload = body.model_dump(mode='json')
    # Preserve the digest of pre-studio requests that omitted box names.
    for box in payload.get('boxes', []):
        if box.get('name') is None:
            box.pop('name', None)
    digest = hashlib.sha256(json.dumps([operation,payload],sort_keys=True).encode()).hexdigest()
    old = await session.scalar(select(MVPCommand).where(MVPCommand.task_id==task.id,MVPCommand.actor_id==user.id,MVPCommand.request_id==str(body.request_id)))
    if old and old.payload_hash != digest:
        fail(409, 'request_id was already used with different content')
    return old.response if old else None, digest


async def record(session, task, user, body, digest, response):
    session.add(MVPCommand(task_id=task.id,actor_id=user.id,request_id=str(body.request_id),payload_hash=digest,response=response))
    await session.commit()
    return response


@router.get('/projects')
async def projects(session: AsyncSession=Depends(get_session), user: Users=Depends(get_current_user)):
    if user.role == UserRole.ADMIN:
        return [dict(id=p.id,name=p.name,role='admin') for p in (await session.scalars(select(Project).where(Project.state=='active'))).all()]
    rows = (await session.execute(select(Project,ProjectMember.role).join(ProjectMember).where(ProjectMember.user_id==user.id,ProjectMember.is_active.is_(True),Project.state=='active'))).all()
    return [dict(id=p.id,name=p.name,role=r) for p,r in rows]


@router.get('/projects/{project_id}/members')
async def members(project_id: str,session: AsyncSession=Depends(get_session),user: Users=Depends(get_current_user)):
    await get_project_access(session,project_id,user)
    rows = (await session.execute(select(Users,ProjectMember.role).join(ProjectMember,Users.id==ProjectMember.user_id).where(ProjectMember.project_id==project_id,ProjectMember.is_active.is_(True),Users.is_active.is_(True)))).all()
    return [dict(id=u.id,full_name=u.full_name,email=u.email,role=r) for u,r in rows]


@router.post('/projects/{project_id}/tasks')
async def create_task(project_id: str,title: str=Form(...,min_length=1,max_length=255),assignee_id: int=Form(...),reviewer_id: int=Form(...),files: list[UploadFile]=File(...),object_name_template: str=Form('{class}-{index}'),import_key: Optional[str]=Form(None,pattern='^[0-9a-f]{64}$'),session: AsyncSession=Depends(get_session),user: Users=Depends(get_current_user)):
    access = await get_project_access(session,project_id,user,write=True)
    require_manager(access)
    if import_key and storage.backend() != 'local':
        fail(422,'Dataset imports require local MVP_STORAGE')
    if import_key:
        # Serialize retries even on SQLite, which ignores SELECT FOR UPDATE.
        await session.execute(update(Project).where(Project.id==project_id).values(current_label_schema_version=Project.current_label_schema_version))
        existing=await session.scalar(select(MVPTask).where(MVPTask.project_id==project_id,MVPTask.import_key==import_key))
        if existing:
            return await detail(session,existing,access,user)
    request_text(title)
    validate_name_template(object_name_template)
    schema=await get_label_schema(session,project_id,access.project.current_label_schema_version)
    await validate_task_assignees(session,project_id,assignee_id,reviewer_id)
    if not 1 <= len(files) <= 20:
        fail(422,'Upload between 1 and 20 images')
    # Validate the entire batch before storing any bytes.
    prepared=[]
    for file in files:
        data=await file.read(storage.MAX_BYTES+1)
        normalized=await run_in_threadpool(storage.normalize,data)
        name=PurePath((file.filename or 'image').replace('\\','/')).name[:255]
        request_text(name)
        prepared.append((name,data,normalized))
    selected=storage.backend()
    task=MVPTask(id=uid(),project_id=project_id,title=title,assignee_id=assignee_id,reviewer_id=reviewer_id,status='in_progress',review_comment='',label_schema=schema,object_name_template=object_name_template,import_key=import_key)
    session.add(task)
    await session.flush()
    created_keys=[]
    try:
        for position,(name,data,normalized) in enumerate(prepared):
            with Image.open(io.BytesIO(normalized)) as image:
                width,height=image.size
            original_key=await run_in_threadpool(storage.put,data,'original',selected)
            created_keys.append(original_key)
            image_key=await run_in_threadpool(storage.put,normalized,'jpg',selected)
            created_keys.append(image_key)
            session.add(MVPItem(task_id=task.id,name=name,position=position,width=width,height=height,storage_backend=selected,image_key=image_key,original_key=original_key,image_sha256=hashlib.sha256(normalized).hexdigest(),original_sha256=hashlib.sha256(data).hexdigest(),revision=0,result='unmarked',boxes=[]))
        await session.flush()
        response=await detail(session,task,access,user)
    except Exception:
        await session.rollback()
        if selected == 'local':
            for key in created_keys:
                try:
                    storage.local_path(key).unlink(missing_ok=True)
                except OSError:
                    pass  # Preserve the original failure; never touch existing objects.
        raise
    # A commit failure can be ambiguous: retain bytes rather than deleting a
    # possibly committed object. Retry by import_key resolves committed work.
    await session.commit()
    return response


@router.get('/projects/{project_id}/tasks')
async def tasks(project_id: str,session: AsyncSession=Depends(get_session),user: Users=Depends(get_current_user)):
    access=await get_project_access(session,project_id,user)
    tasks=(await session.scalars(select(MVPTask).where(MVPTask.project_id==project_id).order_by(MVPTask.title, MVPTask.id))).all()
    return [await detail(session,t,access,user) for t in tasks]


@router.get('/tasks/{task_id}')
async def get_task(task_id: str,session: AsyncSession=Depends(get_session),user: Users=Depends(get_current_user)):
    task,access=await task_access(session,task_id,user)
    return await detail(session,task,access,user)


@router.get('/items/{item_id}/image')
async def image(item_id: str,session: AsyncSession=Depends(get_session),user: Users=Depends(get_current_user)):
    item=await session.get(MVPItem,item_id)
    if not item:
        fail(404,'Image not found')
    await task_access(session,item.task_id,user)
    data=await run_in_threadpool(storage.read,item.image_key,item.storage_backend)
    return Response(data,media_type='image/jpeg',headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})


@router.put('/items/{item_id}/annotations')
async def annotate(item_id: str,body: Annotation,session: AsyncSession=Depends(get_session),user: Users=Depends(get_current_user)):
    item=await session.get(MVPItem,item_id)
    if not item:
        fail(404,'Image not found')
    task,access=await task_access(session,item.task_id,user,write=True)
    old,digest=await replay(session,task,user,body,'annotations:'+item_id)
    if old is not None:
        return old
    if not permissions(task,access,user)['can_edit']:
        fail(403,'Only the assigned annotator can edit an open task')
    await session.refresh(item)
    if item.revision != body.expected_revision:
        fail(409,'Revision conflict: reload the task')
    schema=await task_schema(session,task)
    labels={label['id']:label['name'] for label in schema['labels']}
    for box in body.boxes:
        if box.label_id not in labels:
            fail(422,'Unknown label for this task schema')
        if box.xmax > item.width or box.ymax > item.height:
            fail(422,'Box must lie inside the image dimensions')
    item.revision+=1
    item.result=body.result
    item.boxes=[]
    for index,box in enumerate(body.boxes,1):
        value=box.model_dump(mode='json')
        value['name']=box.name if box.name is not None else object_name(task.object_name_template,labels[box.label_id],index)
        request_text(value['name'])
        if not value['name'].strip() or len(value['name'])>255 or '\x00' in value['name']:
            fail(422,'Object names must contain 1–255 characters')
        item.boxes.append(value)
    session.add(MVPRevision(item_id=item.id,revision=item.revision,actor_id=user.id,result=item.result,boxes=item.boxes))
    return await record(session,task,user,body,digest,dict(revision=item.revision,result=item.result,boxes=item.boxes))


@router.post('/tasks/{task_id}/submit')
async def submit(task_id: str,body: Command,session: AsyncSession=Depends(get_session),user: Users=Depends(get_current_user)):
    task,access=await task_access(session,task_id,user,write=True)
    old,digest=await replay(session,task,user,body,'submit')
    if old is not None:
        return old
    if not permissions(task,access,user)['can_submit']:
        fail(403,'Only the assigned annotator can submit an open task')
    items=await items_for(session,task)
    if not items or any(i.result=='unmarked' for i in items):
        fail(409,'Every image must be marked with boxes or explicitly negative')
    task.status='submitted'
    return await record(session,task,user,body,digest,await detail(session,task,access,user))


def export_zip(task, items, images, schema):
    output=io.BytesIO()
    classes={label['id']: index for index,label in enumerate(schema['labels'])}
    manifest=dict(format='yolo-detection',task_id=task.id,project_id=task.project_id,classes={str(index):label['id'] for index,label in enumerate(schema['labels'])},label_schema=schema,object_name_template=task.object_name_template,split='unsplit',items=[])
    with ZipFile(output,'w',ZIP_DEFLATED) as archive:
        for item,data in zip(items,images):
            labels=[]
            for b in item.boxes:
                xmin,xmax=[min(item.width,max(0,b[key])) for key in ('xmin','xmax')]
                ymin,ymax=[min(item.height,max(0,b[key])) for key in ('ymin','ymax')]
                labels.append(str(classes[b['label_id']])+' '+ ' '.join(f'{v:.8f}' for v in [(xmin+xmax)/(2*item.width),(ymin+ymax)/(2*item.height),(xmax-xmin)/item.width,(ymax-ymin)/item.height]))
            if hashlib.sha256(data).hexdigest() != item.image_sha256:
                fail(409, 'Stored image checksum mismatch')
            archive.writestr('images/'+item.id+'.jpg',data)
            archive.writestr('labels/'+item.id+'.txt','\n'.join(labels)+ ('\n' if labels else ''))
            manifest['items'].append(dict(id=item.id,name=item.name,width=item.width,height=item.height,revision=item.revision,result=item.result,boxes=item.boxes,image_sha256=item.image_sha256,original_sha256=item.original_sha256))
        archive.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False,indent=2))
        names=''.join(f'  {index}: {json.dumps(label["id"],ensure_ascii=False)}\n' for index,label in enumerate(schema['labels']))
        archive.writestr('data.yaml','# TEMPLATE: create independent train/val partitions before training.\npath: .\ntrain: images\n# val: <independent validation image directory>\nnames:\n'+names)
        archive.writestr('README.txt', 'YOLO detection annotations with per-image dimensions. Images are EXIF-oriented RGB JPEG.\nThis export is unsplit; create independent train/validation partitions before training.\nNegative images have empty label files. manifest.json preserves class schema, object names, accepted revisions and image provenance hashes.\n')
    return output.getvalue()


@router.post('/tasks/{task_id}/review')
async def review(task_id: str,body: Review,session: AsyncSession=Depends(get_session),user: Users=Depends(get_current_user)):
    task,access=await task_access(session,task_id,user,write=True)
    old,digest=await replay(session,task,user,body,'review')
    if old is not None:
        return old
    if body.expected_task_revision != task.lock_version - 1:
        fail(409,'Task changed: reload before reviewing')
    if not permissions(task,access,user)['can_review']:
        fail(403,'An independent assigned reviewer must review a submitted task')
    # Check revision authors as well as current assignee; no admin bypass.
    authors=(await session.scalars(select(MVPRevision.actor_id).join(MVPItem).where(MVPItem.task_id==task.id))).all()
    if user.id in authors:
        fail(403,'You cannot review your own annotations')
    if body.decision=='accept':
        items=await items_for(session,task)
        images=[await run_in_threadpool(storage.read,i.image_key,i.storage_backend) for i in items]
        task.export_bytes=await run_in_threadpool(export_zip,task,items,images,await task_schema(session,task))
        task.status='accepted'
    else:
        task.status='returned'
    task.review_comment=body.comment
    return await record(session,task,user,body,digest,await detail(session,task,access,user))


@router.get('/tasks/{task_id}/export')
async def export(task_id: str,session: AsyncSession=Depends(get_session),user: Users=Depends(get_current_user)):
    task,access=await task_access(session,task_id,user)
    if not permissions(task,access,user)['can_export'] or task.export_bytes is None:
        fail(403,'Only managers can export an accepted task')
    return Response(task.export_bytes,media_type='application/zip',headers={'Content-Disposition':f'attachment; filename="annotations-{task.id}.zip"','Cache-Control':'private, no-store'})
