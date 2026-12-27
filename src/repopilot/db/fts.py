"""FTS5 全文索引表与同步触发器。

要点：
- external content 模式：FTS 表只保存倒排索引，正文仍在 code_chunks，不重复存储。
- 触发器保证 FTS 与 code_chunks 同步，业务代码只需操作 code_chunks。
- 使用默认 unicode61 分词：下划线是分隔符，因此搜 ``login`` 能命中 ``user_login``。
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection

# 数据库结构版本。每次修改表结构时加 1，并在 init_db 中写上从上一版升级的办法。
# 1：阶段 1 的表（项目、文件、代码块、全文索引、导入关系）
# 2：新增会话与消息表
# 3：新增 Agent 运行与步骤表（agent_runs / agent_steps）
# 4：新增变更集表（change_sets / change_files）
SCHEMA_VERSION = 4

FTS_TABLE = "code_chunks_fts"

_FTS_COLUMNS = "name, qualified_name, docstring, content"
_OLD_VALUES = "old.name, old.qualified_name, old.docstring, old.content"
_NEW_VALUES = "new.name, new.qualified_name, new.docstring, new.content"

FTS_DDL: tuple[str, ...] = (
    f"""
    CREATE VIRTUAL TABLE IF NOT EXISTS {FTS_TABLE} USING fts5(
        {_FTS_COLUMNS},
        content = 'code_chunks',
        content_rowid = 'id',
        tokenize = 'unicode61'
    )
    """,
    f"""
    CREATE TRIGGER IF NOT EXISTS code_chunks_fts_ai AFTER INSERT ON code_chunks BEGIN
        INSERT INTO {FTS_TABLE}(rowid, {_FTS_COLUMNS}) VALUES (new.id, {_NEW_VALUES});
    END
    """,
    # external content 模式下删除需要写入特殊的 'delete' 命令行，并带上旧值
    f"""
    CREATE TRIGGER IF NOT EXISTS code_chunks_fts_ad AFTER DELETE ON code_chunks BEGIN
        INSERT INTO {FTS_TABLE}({FTS_TABLE}, rowid, {_FTS_COLUMNS})
        VALUES ('delete', old.id, {_OLD_VALUES});
    END
    """,
    f"""
    CREATE TRIGGER IF NOT EXISTS code_chunks_fts_au AFTER UPDATE ON code_chunks BEGIN
        INSERT INTO {FTS_TABLE}({FTS_TABLE}, rowid, {_FTS_COLUMNS})
        VALUES ('delete', old.id, {_OLD_VALUES});
        INSERT INTO {FTS_TABLE}(rowid, {_FTS_COLUMNS}) VALUES (new.id, {_NEW_VALUES});
    END
    """,
)


def get_user_version(conn: Connection) -> int:
    return int(conn.execute(text("PRAGMA user_version")).scalar_one())


def set_user_version(conn: Connection, version: int) -> None:
    # PRAGMA 不支持绑定参数；version 只能是本模块内的整数常量
    if not isinstance(version, int) or version <= 0:
        raise ValueError("version must be a positive int")
    conn.execute(text(f"PRAGMA user_version = {version}"))
