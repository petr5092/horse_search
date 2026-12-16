from uuid import uuid4
from datetime import datetime, timezone
from sqlalchemy import Column, String, Integer, ForeignKey, JSON, LargeBinary, UniqueConstraint, DateTime
from app.database import Base


def uid():
    return str(uuid4())


class MVPTask(Base):
    __tablename__ = 'mvp_tasks'
    id = Column(String(36), primary_key=True, default=uid)
    project_id = Column(String(36), ForeignKey('projects.id'), nullable=False, index=True)
    title = Column(String(255), nullable=False)
    assignee_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    reviewer_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    status = Column(String(20), nullable=False, default='in_progress')
    lock_version = Column(Integer, nullable=False, default=0)
    review_comment = Column(String(4000), nullable=False, default='')
    export_bytes = Column(LargeBinary, nullable=True)
    label_schema = Column(JSON, nullable=True)  # NULL denotes legacy version-1 tasks.
    object_name_template = Column(String(255), nullable=False, default='{class}-{index}')
    import_key = Column(String(64), nullable=True)
    __table_args__ = (UniqueConstraint('project_id', 'import_key', name='uq_mvp_task_import'),)


class MVPItem(Base):
    __tablename__ = 'mvp_items'
    id = Column(String(36), primary_key=True, default=uid)
    task_id = Column(String(36), ForeignKey('mvp_tasks.id'), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    position = Column(Integer, nullable=False, default=0)
    storage_backend = Column(String(16), nullable=False)
    image_key = Column(String(255), nullable=False)
    original_key = Column(String(255), nullable=False)
    image_sha256 = Column(String(64), nullable=False)
    original_sha256 = Column(String(64), nullable=False)
    width = Column(Integer, nullable=False, default=640)
    height = Column(Integer, nullable=False, default=640)
    revision = Column(Integer, nullable=False, default=0)
    result = Column(String(16), nullable=False, default='unmarked')
    boxes = Column(JSON, nullable=False, default=list)


class MVPRevision(Base):
    __tablename__ = 'mvp_revisions'
    item_id = Column(String(36), ForeignKey('mvp_items.id'), primary_key=True)
    revision = Column(Integer, primary_key=True)
    actor_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    result = Column(String(16), nullable=False)
    boxes = Column(JSON, nullable=False)


class MVPCommand(Base):
    __tablename__ = 'mvp_commands'
    id = Column(String(36), primary_key=True, default=uid)
    task_id = Column(String(36), ForeignKey('mvp_tasks.id'), nullable=False)
    actor_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    request_id = Column(String(36), nullable=False)
    payload_hash = Column(String(64), nullable=False)
    response = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    __table_args__ = (UniqueConstraint('task_id', 'actor_id', 'request_id'),)
