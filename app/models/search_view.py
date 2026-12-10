from sqlalchemy import Column, Index, Integer, Table, Text
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR

from app.db.base_class import Base

search_view_v1 = Table(
    "search_view_v1",
    Base.metadata,
    Column("work_id", Integer, primary_key=True),
    Column("author_ids", JSONB),
    Column("series_id", Integer),
    Column("document", TSVECTOR),
    Column("content", Text),
    Index("uix_search_view_work_id", "work_id", unique=True),
)
