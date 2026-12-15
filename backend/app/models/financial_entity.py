"""我方收付、开票主体。合作渠道、客户的资料分别保存在原档案中。"""

from typing import Literal

from sqlalchemy import Column, Integer, String, event

from app.database import Base

EntityCode = Literal["press", "media"]
ENTITY_NAMES = {
    "press": "《中国经营报》社有限公司",
    "media": "北京营报传媒文化发展有限责任公司",
}


class FinancialEntity(Base):
    __tablename__ = "financial_entities"

    id = Column(Integer, primary_key=True)
    code = Column(String(16), nullable=False, unique=True)
    name = Column(String(128), nullable=False)
    tax_no = Column(String(64))
    registered_address = Column(String(255))
    phone = Column(String(64))
    bank_name = Column(String(128))
    bank_account = Column(String(64))
    version = Column(Integer, nullable=False, default=1, server_default="1")


@event.listens_for(FinancialEntity.__table__, "after_create")
def seed_entities(table, connection, **kwargs) -> None:
    """通过 metadata 创建的隔离库也需要与正式迁移相同的两条主数据。"""
    connection.execute(table.insert(), [
        {"code": code, "name": name} for code, name in ENTITY_NAMES.items()
    ])
