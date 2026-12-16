"""End-to-end Python MVP contract tests, isolated SQLite and local storage only."""
import asyncio
import io
import json
import os
from uuid import uuid4
from zipfile import ZipFile

os.environ['HORSE_ENV_FILE']='/dev/null'
os.environ['DATABASE_URL']='sqlite+aiosqlite:///:memory:'
os.environ['SECRET_KEY']='mvp-test-key-at-least-32-characters-long'

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
from sqlalchemy import select,func
from app.config import settings
from app.database import Base,get_session
from app.mvp.router import router
from app.mvp.models import MVPTask,MVPItem,MVPRevision,MVPCommand
from app.mvp.storage import normalize
from app.projects.models import Project,ProjectMember,LabelSchemaVersion
from app.users.dependencies import get_current_user
from app.users.models import Users,UserRole


@pytest.fixture
def demo(tmp_path,monkeypatch):
    monkeypatch.setattr(settings,'MVP_STORAGE','local')
    monkeypatch.setattr(settings,'MVP_DATA_DIR',str(tmp_path/'objects'))
    engine=create_async_engine(f'sqlite+aiosqlite:///{tmp_path}/test.db')
    sessions=async_sessionmaker(engine,expire_on_commit=False)
    users={i:Users(id=i,email=f'{i}@example.test',full_name=f'User {i}',hashed_password='unused',role=r,is_active=True) for i,r in [(1,UserRole.ADMIN),(2,UserRole.MANAGER),(3,UserRole.ANNOTATOR),(4,UserRole.REVIEWER),(5,UserRole.ANNOTATOR)]}
    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            session.add_all(list(users.values()))
            session.add(Project(id='demo',name='Demo',label_schema_id='schema',state='active'))
            await session.flush()
            session.add(LabelSchemaVersion(schema_id='schema',version=1,project_id='demo',labels=[{'id':'horse','name':'Лошадь'}]))
            for i,r in [(2,'manager'),(3,'annotator'),(4,'reviewer')]:
                session.add(ProjectMember(project_id='demo',user_id=i,role=r,is_active=True))
            await session.commit()
    asyncio.run(setup())
    async def dep():
        async with sessions() as session:
            yield session
    app=FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session]=dep
    current=[2]
    app.dependency_overrides[get_current_user]=lambda:users[current[0]]
    with TestClient(app) as api:
        yield api,current,sessions,tmp_path
    asyncio.run(engine.dispose())


def image_bytes(size=(320,160)):
    data=io.BytesIO()
    Image.new('RGB',size,'red').save(data,format='PNG')
    return data.getvalue()


def new_task(api):
    response=api.post('/api/mvp/projects/demo/tasks',data={'title':'Horses','assignee_id':3,'reviewer_id':4},files=[('files',('horse.png',image_bytes(),'image/png')),('files',('empty.png',image_bytes(),'image/png'))])
    assert response.status_code==200,response.text
    return response.json()


def save(api,item,result='negative',revision=0,request_id=None,boxes=None):
    return api.put(f'/api/mvp/items/{item}/annotations',json={'request_id':request_id or str(uuid4()),'expected_revision':revision,'result':result,'boxes':boxes or []})


def command(api,task,operation,**fields):
    if operation == 'review' and 'expected_task_revision' not in fields:
        fields['expected_task_revision']=api.get(f'/api/mvp/tasks/{task}').json()['task_revision']
    return api.post(f'/api/mvp/tasks/{task}/{operation}',json={'request_id':str(uuid4()),**fields})


def test_complete_review_return_export_and_replay(demo):
    api,current,sessions,_=demo
    task=new_task(api)
    task_id=task['id']
    first,second=[i['id'] for i in task['items']]
    current[0]=3
    assert command(api,task_id,'submit').status_code==409
    box={'id':str(uuid4()),'xmin':64,'ymin':32,'xmax':192,'ymax':128,'label_id':'horse'}
    request_id=str(uuid4())
    response=save(api,first,'has_objects',request_id=request_id,boxes=[box])
    assert response.status_code==200,response.text
    assert response.json()['revision']==1
    assert save(api,first,'has_objects',request_id=request_id,boxes=[box]).json()==response.json()
    assert save(api,first).status_code==409
    assert save(api,first,request_id=request_id).status_code==409
    assert save(api,second).status_code==200
    assert command(api,task_id,'submit').status_code==200
    assert save(api,first,revision=1).status_code==403
    assert command(api,task_id,'review',decision='accept').status_code==403
    current[0]=1
    assert command(api,task_id,'review',decision='accept').status_code==403
    current[0]=4
    assert command(api,task_id,'review',decision='return',comment='Check bounds').json()['status']=='returned'
    current[0]=3
    assert api.get(f'/api/mvp/tasks/{task_id}').json()['can_edit']
    assert command(api,task_id,'submit').status_code==200
    current[0]=4
    accepted=command(api,task_id,'review',decision='accept')
    assert accepted.status_code==200,accepted.text
    assert accepted.json()['status']=='accepted'
    assert api.get(f'/api/mvp/tasks/{task_id}/export').status_code==403
    current[0]=2
    export=api.get(f'/api/mvp/tasks/{task_id}/export')
    assert export.status_code==200
    assert api.get(f'/api/mvp/tasks/{task_id}/export').content==export.content
    with ZipFile(io.BytesIO(export.content)) as archive:
        assert archive.read(f'labels/{second}.txt')==b''
        values=archive.read(f'labels/{first}.txt').decode().split()
        assert values[0]=='0'
        assert list(map(float,values[1:]))==pytest.approx([.4,.5,.4,.6])
        manifest=json.loads(archive.read('manifest.json'))
        assert len(manifest['items'])==2
    async def persisted():
        async with sessions() as s:
            assert (await s.get(MVPTask,task_id)).export_bytes==export.content
            assert await s.scalar(select(func.count()).select_from(MVPRevision))==2
            assert await s.scalar(select(func.count()).select_from(MVPCommand))==6
    asyncio.run(persisted())
    current[0]=3
    assert save(api,first,revision=1).status_code==403
    # Retries still return original response after task transition, never reapply.
    assert save(api,first,'has_objects',request_id=request_id,boxes=[box]).status_code==200


def test_access_validation_and_image_recipe(demo):
    api,current,_,tmp_path=demo
    task=new_task(api)
    item=task['items'][0]['id']
    assert api.get(f'/api/mvp/tasks/{task["id"]}/export').status_code==403
    image=api.get(f'/api/mvp/items/{item}/image')
    assert image.status_code==200
    with Image.open(io.BytesIO(image.content)) as normalized:
        assert normalized.size==(320,160)
        assert normalized.getpixel((160,80))[0]>240
    current[0]=5
    assert api.get(f'/api/mvp/tasks/{task["id"]}').status_code==404
    assert api.get(f'/api/mvp/items/{item}/image').status_code==404
    assert api.get(f'/api/mvp/tasks/{task["id"]}/export').status_code==404
    current[0]=3
    assert save(api,item,'has_objects').status_code==422
    assert save(api,item,'negative',boxes=[{'id':str(uuid4()),'xmin':-1,'xmax':1,'ymin':0,'ymax':1,'label_id':'horse'}]).status_code==422
    current[0]=2
    bad=api.post('/api/mvp/projects/demo/tasks',data={'title':'Bad','assignee_id':3,'reviewer_id':4},files=[('files',('bad.png',b'no image','image/png'))])
    assert bad.status_code==422
    assert len(list((tmp_path/'objects').iterdir()))==4


def test_own_authored_review_is_forbidden(demo):
    api,current,sessions,_=demo
    task=new_task(api)
    current[0]=3
    for item in task['items']:
        assert save(api,item['id']).status_code==200
    command(api,task['id'],'submit')
    # Simulate historical reassignment: current reviewer authored an old revision.
    async def historical_author():
        async with sessions() as s:
            rev=await s.get(MVPRevision,(task['items'][0]['id'],1))
            rev.actor_id=4
            await s.commit()
    asyncio.run(historical_author())
    current[0]=4
    assert command(api,task['id'],'review',decision='accept').status_code==403


def test_concurrent_saves_serialize_without_lost_update(demo):
    from concurrent.futures import ThreadPoolExecutor
    api,current,sessions,_=demo
    task=new_task(api)
    item=task['items'][0]['id']
    current[0]=3
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures=[pool.submit(save,api,item) for _ in range(2)]
        responses=[f.result() for f in futures]
    assert sorted(r.status_code for r in responses)==[200,409]
    reloaded=api.get(f'/api/mvp/tasks/{task["id"]}').json()
    assert next(i for i in reloaded['items'] if i['id']==item)['revision']==1
    async def count():
        async with sessions() as session:
            assert await session.scalar(select(func.count()).select_from(MVPRevision))==1
    asyncio.run(count())


def test_stale_review_and_corrupted_image_block_acceptance(demo):
    api,current,sessions,tmp_path=demo
    task=new_task(api)
    current[0]=3
    for item in task['items']:
        assert save(api,item['id']).status_code==200
    submitted=command(api,task['id'],'submit').json()
    first_revision=submitted['task_revision']
    current[0]=4
    assert command(api,task['id'],'review',decision='return').status_code==200
    current[0]=3
    assert command(api,task['id'],'submit').status_code==200
    current[0]=4
    assert command(api,task['id'],'review',decision='accept',expected_task_revision=first_revision).status_code==409
    async def key():
        async with sessions() as session:
            return (await session.get(MVPItem,task['items'][0]['id'])).image_key
    (tmp_path/'objects'/asyncio.run(key())).write_bytes(b'corrupt')
    assert command(api,task['id'],'review',decision='accept').status_code==409
    assert api.get(f'/api/mvp/tasks/{task["id"]}').json()['status']=='submitted'


def test_custom_schema_names_snapshot_native_export_and_import_retry(demo):
    api,current,sessions,_=demo
    async def schema_change():
        async with sessions() as session:
            project=await session.get(Project,'demo')
            project.current_label_schema_version=2
            session.add(LabelSchemaVersion(schema_id='schema',version=2,project_id='demo',labels=[{'id':'cat','name':'Кошка'},{'id':'dog','name':'Собака'}]))
            await session.commit()
    asyncio.run(schema_change())
    form={'title':'Frames','assignee_id':3,'reviewer_id':4,'object_name_template':'{class}_{index}','import_key':'a'*64}
    files=[('files',('frame001.jpg',image_bytes((640,480)),'image/jpeg'))]
    response=api.post('/api/mvp/projects/demo/tasks',data=form,files=files)
    assert response.status_code==200,response.text
    task=response.json()
    assert task['label_schema']['version']==2
    item=task['items'][0]
    assert (item['width'],item['height'])==(640,480)
    current[0]=3
    boxes=[{'id':str(uuid4()),'xmin':0,'ymin':0,'xmax':640,'ymax':480,'label_id':'dog'},
           {'id':str(uuid4()),'xmin':32,'ymin':48,'xmax':320,'ymax':240,'label_id':'cat','name':'Мурка'}]
    saved=save(api,item['id'],'has_objects',boxes=boxes)
    assert saved.status_code==200,saved.text
    assert [b['name'] for b in saved.json()['boxes']]==['Собака_001','Мурка']
    bad=[dict(boxes[0],ymax=481)]
    assert save(api,item['id'],'has_objects',revision=1,boxes=bad).status_code==422
    assert save(api,item['id'],'has_objects',revision=1,boxes=[dict(boxes[0],label_id='horse')]).status_code==422
    current[0]=2
    retry=api.post('/api/mvp/projects/demo/tasks',data=dict(form,title='Ignored retry'),files=files)
    assert retry.status_code==200,retry.text
    assert retry.json()['id']==task['id'] and retry.json()['title']=='Frames'
    assert retry.json()['items'][0]['revision']==1
    async def advance_schema():
        async with sessions() as session:
            project=await session.get(Project,'demo')
            project.current_label_schema_version=3
            session.add(LabelSchemaVersion(schema_id='schema',version=3,project_id='demo',labels=[{'id':'object','name':'Объект'}]))
            await session.commit()
    asyncio.run(advance_schema())
    assert api.get(f'/api/mvp/tasks/{task["id"]}').json()['label_schema']==task['label_schema']
    current[0]=3
    assert command(api,task['id'],'submit').status_code==200
    current[0]=4
    assert command(api,task['id'],'review',decision='accept').status_code==200
    current[0]=2
    with ZipFile(io.BytesIO(api.get(f'/api/mvp/tasks/{task["id"]}/export').content)) as archive:
        lines=archive.read(f'labels/{item["id"]}.txt').decode().splitlines()
        assert lines[0]=='1 0.50000000 0.50000000 1.00000000 1.00000000'
        manifest=json.loads(archive.read('manifest.json'))
        assert manifest['items'][0]['boxes'][1]['name']=='Мурка'
        assert manifest['items'][0]['height']==480


def test_legacy_task_schema_and_names_read_unchanged(demo):
    api,current,sessions,_=demo
    task=new_task(api)
    async def legacy():
        async with sessions() as session:
            old=await session.get(MVPTask,task['id'])
            old.label_schema=None
            item=await session.get(MVPItem,task['items'][0]['id'])
            item.width=item.height=640
            item.boxes=[dict(id=str(uuid4()),xmin=0,ymin=0,xmax=640,ymax=640,label_id='horse')]
            await session.commit()
    asyncio.run(legacy())
    loaded=api.get(f'/api/mvp/tasks/{task["id"]}').json()
    assert loaded['label_schema']['version']==1
    assert loaded['items'][0]['height']==640
    assert 'name' not in loaded['items'][0]['boxes'][0]


def test_invalid_template_and_nonlocal_bulk_import_rejected(demo,monkeypatch):
    api,_,_,_=demo
    form={'title':'Invalid','assignee_id':3,'reviewer_id':4}
    files=[('files',('x.png',image_bytes(),'image/png'))]
    assert api.post('/api/mvp/projects/demo/tasks',data=dict(form,object_name_template='{unknown}'),files=files).status_code==422
    monkeypatch.setattr(settings,'MVP_STORAGE','s3')
    response=api.post('/api/mvp/projects/demo/tasks',data=dict(form,import_key='b'*64),files=files)
    assert response.status_code==422 and 'local' in response.text


def test_template_literal_substitution_and_request_text():
    from app.mvp.router import Box, object_name, validate_name_template
    from pydantic import ValidationError
    assert object_name('{class}-{index}', 'Класс {index}', 2)=='Класс {index}-002'
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        validate_name_template('{class}')
    for value in ['bad\x00name','bad\nname','bad\ud800name']:
        with pytest.raises(ValidationError):
            Box(id=uuid4(),xmin=0,ymin=0,xmax=1,ymax=1,label_id='horse',name=value)


def test_failed_local_import_cleans_only_new_objects(demo,monkeypatch):
    from app.mvp import storage
    from fastapi import HTTPException
    api,_,sessions,tmp_path=demo
    task=new_task(api)
    original_keys={path.name for path in (tmp_path/'objects').iterdir()}
    put=storage.put
    calls=[0]
    def fail_put(*args):
        calls[0]+=1
        if calls[0]==2:
            raise HTTPException(503,'Injected storage failure')
        return put(*args)
    monkeypatch.setattr(storage,'put',fail_put)
    response=api.post('/api/mvp/projects/demo/tasks',data={'title':'Failure','assignee_id':3,'reviewer_id':4,'import_key':'c'*64},files=[('files',('frame.jpg',image_bytes(),'image/jpeg'))])
    assert response.status_code==503
    assert {path.name for path in (tmp_path/'objects').iterdir()}==original_keys
    async def count():
        async with sessions() as session:
            assert await session.scalar(select(func.count()).select_from(MVPTask))==1
    asyncio.run(count())
    assert api.get(f'/api/mvp/tasks/{task["id"]}').status_code==200
