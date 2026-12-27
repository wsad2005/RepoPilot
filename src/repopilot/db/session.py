"""数据库引擎、会话与初始化。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import URL, Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.sql import text

from repopilot.db import fts
from repopilot.db.models import Base
from repopilot.exceptions import StorageError

SessionFactory = sessionmaker[Session]


def create_db_engine(db_path: Path) -> Engine:
    """创建 SQLite 引擎。URL.create 能正确处理 Windows 路径中的盘符与特殊字符。"""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(URL.create("sqlite+pysqlite", database=str(db_path)))

    @event.listens_for(engine, "connect")
    def _set_pragmas(dbapi_conn: object, _record: object) -> None:
        # SQLite 默认不启用外键约束，必须逐连接显式打开，否则级联删除不会生效。
        # 连接池复用的是同一个底层连接，所以在 connect 时设置一次即可。
        cursor = dbapi_conn.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.close()

    return engine


@contextmanager
def session_scope(bind: Engine | SessionFactory) -> Iterator[Session]:
    """一个事务：正常结束提交，异常回滚。需要原子性的操作（如索引）必须在其中执行。

    ``bind`` 可以是引擎，也可以是由引擎创建的会话工厂。
    """
    session = Session(bind=bind)
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def init_db(engine: Engine) -> None:
    """建表、建 FTS5 索引与触发器，并把旧版本数据库升级到当前版本。可重复调用。"""
    try:
        with engine.begin() as conn:
            current = fts.get_user_version(conn)
            if current > fts.SCHEMA_VERSION:
                raise StorageError(
                    f"数据库由更新版本的 RepoPilot 创建（结构版本 {current}，"
                    f"当前程序支持 {fts.SCHEMA_VERSION}），请升级程序",
                    details={"db_version": current, "supported_version": fts.SCHEMA_VERSION},
                )
            # create_all 只创建不存在的表，已有表不会被改动，因此对旧版本数据库也安全
            Base.metadata.create_all(conn)
            for ddl in fts.FTS_DDL:
                conn.execute(text(ddl))
            # 版本 1 → 2、2 → 3、3 → 4 都只新增表，create_all 已经完成升级，无需数据迁移
            if current < fts.SCHEMA_VERSION:
                fts.set_user_version(conn, fts.SCHEMA_VERSION)
    except StorageError:
        raise
    except Exception as exc:
        raise StorageError(f"数据库初始化失败: {exc}") from exc
