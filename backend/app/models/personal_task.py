from sqlalchemy import Boolean, Column, Date, ForeignKey, Index, Integer, String, UniqueConstraint

from app.database import Base


class PersonalTask(Base):
    __tablename__ = "personal_tasks"
    __table_args__ = (
        Index("ix_task_owner_done_due", "owner_id", "done", "due"),
        UniqueConstraint("owner_id", "request_id", name="uq_task_owner_request"),
    )

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    request_id = Column(String(36), nullable=False)
    title = Column(String(120), nullable=False)
    publication = Column(String(12), nullable=False)
    due = Column(Date, nullable=False)
    urgent = Column(Boolean, nullable=False)
    frequency = Column(String(12), nullable=False)
    done = Column(Boolean, nullable=False, default=False)
    version = Column(Integer, nullable=False)
    __mapper_args__ = {"version_id_col": version}
