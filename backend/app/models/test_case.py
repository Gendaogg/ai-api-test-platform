from typing import Any

from sqlalchemy import Boolean, ForeignKey, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class TestCase(Base):
    __tablename__ = "test_cases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    endpoint_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("api_endpoints.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    category: Mapped[str] = mapped_column(
        String(30), default="functional", nullable=False
    )
    order_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    body_type: Mapped[str] = mapped_column(String(20), default="json", nullable=False)
    request_headers: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, nullable=False
    )
    path_params: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, nullable=False
    )
    request_params: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, nullable=False
    )
    request_body: Mapped[Any] = mapped_column(
        JSON, default=dict, nullable=False
    )
    extractors: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=list, nullable=False
    )
    assertions: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=list, nullable=False
    )
    is_ai_generated: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
