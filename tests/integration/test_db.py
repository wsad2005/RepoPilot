"""数据库基础测试：建表、FTS5 同步、级联删除、外键约束、schema 版本。"""

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from repopilot.db import fts
from repopilot.db.models import (
    AgentRun,
    AgentStep,
    ChangeFile,
    ChangeSet,
    CodeChunk,
    Conversation,
    File,
    ImportEdge,
    Message,
    Project,
)
from repopilot.db.session import create_db_engine, init_db, session_scope
from repopilot.exceptions import StorageError


@pytest.fixture
def engine(tmp_path):
    engine = create_db_engine(tmp_path / "sub" / "repopilot.db")
    init_db(engine)
    init_db(engine)  # 必须可重复调用
    return engine


def _fts_search(session, query: str) -> list[str]:
    sql = text(
        "SELECT c.id, c.name FROM code_chunks_fts f "
        "JOIN code_chunks c ON c.id = f.rowid "
        "WHERE code_chunks_fts MATCH :q ORDER BY bm25(code_chunks_fts)"
    )
    return [row.name for row in session.execute(sql, {"q": query})]


@pytest.fixture
def seeded(engine):
    """一个项目、一个文件、两个代码块。"""
    with session_scope(engine) as session:
        project = Project(name="demo", root_path="C:/demo")
        session.add(project)
        session.flush()
        file = File(
            project_id=project.id,
            rel_path="pkg/auth.py",
            suffix=".py",
            size_bytes=100,
            content_hash="a" * 64,
            parse_status="ok",
        )
        session.add(file)
        session.flush()
        for start, end, name, content in (
            (1, 3, "user_login", "def user_login(password): ..."),
            (5, 8, "upload_file", "def upload_file(data): ..."),
        ):
            session.add(
                CodeChunk(
                    project_id=project.id,
                    file_id=file.id,
                    lang="python",
                    kind="function",
                    name=name,
                    qualified_name=f"pkg.auth.{name}",
                    start_line=start,
                    end_line=end,
                    content=content,
                    content_hash="b" * 64,
                )
            )
        session.commit()
        return project.id, file.id


def test_schema_version_and_fts_table(engine):
    with engine.connect() as conn:
        assert fts.get_user_version(conn) == fts.SCHEMA_VERSION == 4
        names = {r[0] for r in conn.execute(text("SELECT name FROM sqlite_master"))}
    assert {
        "projects",
        "files",
        "code_chunks",
        "import_edges",
        "code_chunks_fts",
        "conversations",
        "messages",
        "agent_runs",
        "agent_steps",
        "change_sets",
        "change_files",
    } <= names
    assert {"code_chunks_fts_ai", "code_chunks_fts_ad", "code_chunks_fts_au"} <= names


def test_fts_follows_inserts_and_underscore_is_separator(engine, seeded):
    with session_scope(engine) as session:
        assert _fts_search(session, "login") == ["user_login"]
        assert _fts_search(session, "upload") == ["upload_file"]
        assert _fts_search(session, "nothing_here") == []


def test_fts_follows_updates_and_deletes(engine, seeded):
    with session_scope(engine) as session:
        chunk = session.query(CodeChunk).filter_by(name="user_login").one()
        chunk.content = "def user_logout(session): ..."
        session.commit()
        # 名称列未变，仍按 name 命中；内容列的旧词必须已从索引中移除，新词必须可查到
        assert _fts_search(session, "login") == ["user_login"]
        assert _fts_search(session, "password") == []
        assert _fts_search(session, "session") == ["user_login"]

        session.delete(chunk)
        session.commit()
        assert _fts_search(session, "logout") == []


def test_deleting_file_cascades_to_chunks_and_fts(engine, seeded):
    project_id, file_id = seeded
    with session_scope(engine) as session:
        session.delete(session.get(File, file_id))
        session.commit()
        assert session.query(CodeChunk).count() == 0
        assert _fts_search(session, "login") == []


def test_deleting_project_cascades_everything(engine, seeded):
    project_id, file_id = seeded
    with session_scope(engine) as session:
        other = File(
            project_id=project_id,
            rel_path="x.py",
            suffix=".py",
            size_bytes=1,
            content_hash="c" * 64,
            parse_status="ok",
        )
        session.add(other)
        session.flush()
        session.add(
            ImportEdge(
                project_id=project_id,
                from_file_id=file_id,
                line=1,
                module="x",
                level=0,
                resolved_file_id=other.id,
            )
        )
        session.delete(session.get(Project, project_id))
        session.commit()
        for model in (Project, File, CodeChunk, ImportEdge):
            assert session.query(model).count() == 0
        assert _fts_search(session, "login") == []


def test_foreign_keys_are_enforced(engine, seeded):
    project_id, _file_id = seeded
    with pytest.raises(IntegrityError), session_scope(engine) as session:
        session.add(
            CodeChunk(
                project_id=project_id,
                file_id=99999,
                lang="python",
                kind="text",
                start_line=1,
                end_line=1,
                content="x",
                content_hash="d" * 64,
            )
        )


def test_unique_project_path(engine, seeded):
    with pytest.raises(IntegrityError), session_scope(engine) as session:
        session.add(Project(name="again", root_path="C:/demo"))


# ---------- 结构版本升级 ----------


def test_version_1_database_is_upgraded_in_place(engine):
    """阶段 1 的数据库（版本 1，没有会话表与 Agent 表）启动时原地升级，原有数据保留。"""
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE agent_steps"))
        conn.execute(text("DROP TABLE agent_runs"))
        conn.execute(text("DROP TABLE change_files"))
        conn.execute(text("DROP TABLE change_sets"))
        conn.execute(text("DROP TABLE messages"))
        conn.execute(text("DROP TABLE conversations"))
        fts.set_user_version(conn, 1)
    with session_scope(engine) as session:
        session.add(Project(name="old", root_path="C:/old"))
    init_db(engine)
    with engine.begin() as conn:
        assert fts.get_user_version(conn) == 4
        tables = {
            row[0]
            for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))
        }
        assert {
            "conversations",
            "messages",
            "agent_runs",
            "agent_steps",
            "change_sets",
            "change_files",
            "projects",
        } <= tables
    with session_scope(engine) as session:
        assert [p.name for p in session.scalars(select(Project))] == ["old"]
        # 升级后的新表可以正常写入，并与旧表通过外键关联
        conversation = Conversation(project_id=session.scalar(select(Project.id)), title="t")
        session.add(conversation)
        session.flush()
        session.add(Message(conversation_id=conversation.id, role="user", content="hi"))


def test_version_2_database_is_upgraded_in_place(engine, seeded):
    """阶段 2 的数据库（版本 2，没有 Agent 表与变更集表）启动时升级到 4，原有数据保留。"""
    project_id, _file_id = seeded
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE agent_steps"))
        conn.execute(text("DROP TABLE agent_runs"))
        conn.execute(text("DROP TABLE change_files"))
        conn.execute(text("DROP TABLE change_sets"))
        fts.set_user_version(conn, 2)
    init_db(engine)
    with engine.begin() as conn:
        assert fts.get_user_version(conn) == 4
    with session_scope(engine) as session:
        # 原有数据仍在，且新表可以正常写入并关联到旧表
        assert session.get(Project, project_id) is not None
        run = AgentRun(project_id=project_id, task="t", status="pending")
        session.add(run)
        session.flush()
        step = AgentStep(run_id=run.id, seq=1, state="planning", result="{}", duration_ms=1)
        session.add(step)
        session.flush()
        assert session.get(AgentStep, step.id).run_id == run.id


def test_version_3_database_is_upgraded_in_place(engine, seeded):
    """阶段 3 的数据库（版本 3，没有变更集表）启动时升级到 4，Agent 数据保留。"""
    project_id, _file_id = seeded
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE change_files"))
        conn.execute(text("DROP TABLE change_sets"))
        fts.set_user_version(conn, 3)
    init_db(engine)
    with engine.begin() as conn:
        assert fts.get_user_version(conn) == 4
    with session_scope(engine) as session:
        run = AgentRun(project_id=project_id, task="t", status="done")
        session.add(run)
        session.flush()
        changeset = ChangeSet(
            project_id=project_id,
            run_id=run.id,
            title="t",
            plan="p",
            status="pending",
            confirm_token="tok",
        )
        session.add(changeset)
        session.flush()
        session.add(
            ChangeFile(
                change_set_id=changeset.id,
                rel_path="pkg/auth.py",
                old_hash="a" * 64,
                new_hash="b" * 64,
                diff_text="--- a\n+++ b\n",
                old_content="a",
                new_content="b",
                encoding="utf-8",
            )
        )
        session.flush()
        assert session.get(ChangeFile, 1).change_set_id == changeset.id


def test_agent_step_sequence_is_unique_per_run(engine, seeded):
    project_id, _file_id = seeded
    with session_scope(engine) as session:
        run = AgentRun(project_id=project_id, task="t", status="pending")
        session.add(run)
        session.flush()
        run_id = run.id
        session.add(AgentStep(run_id=run_id, seq=1, state="planning", result="{}", duration_ms=1))
        session.flush()
    with pytest.raises(IntegrityError), session_scope(engine) as session:
        session.add(AgentStep(run_id=run_id, seq=1, state="reasoning", result="{}", duration_ms=1))


def test_deleting_run_cascades_to_steps(engine, seeded):
    project_id, _file_id = seeded
    with session_scope(engine) as session:
        run = AgentRun(project_id=project_id, task="t", status="pending")
        session.add(run)
        session.flush()
        run_id = run.id
        session.add(AgentStep(run_id=run_id, seq=1, state="planning", result="{}", duration_ms=1))
    with session_scope(engine) as session:
        session.delete(session.get(AgentRun, run_id))
    with session_scope(engine) as session:
        assert session.scalars(select(AgentRun)).all() == []
        assert session.scalars(select(AgentStep)).all() == []


def test_deleting_project_removes_its_agent_runs(engine, seeded):
    project_id, _file_id = seeded
    with session_scope(engine) as session:
        run = AgentRun(project_id=project_id, task="t", status="running")
        session.add(run)
        session.flush()
        session.add(AgentStep(run_id=run.id, seq=1, state="planning", result="{}", duration_ms=1))
        session.delete(session.get(Project, project_id))
    with session_scope(engine) as session:
        assert session.scalars(select(AgentRun)).all() == []
        assert session.scalars(select(AgentStep)).all() == []


def test_cannot_attach_run_to_missing_project(engine):
    with pytest.raises(IntegrityError), session_scope(engine) as session:
        session.add(AgentRun(project_id=99999, task="t", status="pending"))


# ---------- 变更集 ----------


def _changeset(session, project_id, run_id=None) -> ChangeSet:
    changeset = ChangeSet(
        project_id=project_id,
        run_id=run_id,
        title="标题",
        plan="计划",
        status="pending",
        confirm_token="token",
    )
    session.add(changeset)
    session.flush()
    session.add(
        ChangeFile(
            change_set_id=changeset.id,
            rel_path="pkg/auth.py",
            old_hash="a" * 64,
            new_hash="b" * 64,
            diff_text="diff",
            old_content="old",
            new_content="new",
            encoding="utf-8",
        )
    )
    session.flush()
    return changeset


def test_change_files_are_unique_per_changeset(engine, seeded):
    project_id, _ = seeded
    with session_scope(engine) as session:
        changeset_id = _changeset(session, project_id).id
    with pytest.raises(IntegrityError), session_scope(engine) as session:
        session.add(
            ChangeFile(
                change_set_id=changeset_id,
                rel_path="pkg/auth.py",
                old_hash="a" * 64,
                new_hash="c" * 64,
                diff_text="diff",
                old_content="old",
                new_content="other",
                encoding="utf-8",
            )
        )


def test_deleting_changeset_cascades_to_files(engine, seeded):
    project_id, _ = seeded
    with session_scope(engine) as session:
        changeset_id = _changeset(session, project_id).id
    with session_scope(engine) as session:
        session.delete(session.get(ChangeSet, changeset_id))
    with session_scope(engine) as session:
        assert session.scalars(select(ChangeSet)).all() == []
        assert session.scalars(select(ChangeFile)).all() == []


def test_deleting_run_keeps_changeset_but_clears_link(engine, seeded):
    project_id, _ = seeded
    with session_scope(engine) as session:
        run = AgentRun(project_id=project_id, task="t", status="done")
        session.add(run)
        session.flush()
        changeset_id = _changeset(session, project_id, run_id=run.id).id
        session.delete(run)
    with session_scope(engine) as session:
        assert session.get(ChangeSet, changeset_id).run_id is None


def test_deleting_project_removes_its_changesets(engine, seeded):
    project_id, _ = seeded
    with session_scope(engine) as session:
        _changeset(session, project_id)
        session.delete(session.get(Project, project_id))
    with session_scope(engine) as session:
        assert session.scalars(select(ChangeSet)).all() == []
        assert session.scalars(select(ChangeFile)).all() == []


def test_database_from_newer_version_is_rejected(engine):
    with engine.begin() as conn:
        fts.set_user_version(conn, fts.SCHEMA_VERSION + 1)
    with pytest.raises(StorageError) as info:
        init_db(engine)
    # 新版本的数据库不能被旧程序改动
    assert info.value.details == {
        "db_version": fts.SCHEMA_VERSION + 1,
        "supported_version": fts.SCHEMA_VERSION,
    }


def test_deleting_project_removes_its_conversations(engine, seeded):
    with session_scope(engine) as session:
        project = session.scalars(select(Project)).one()
        conversation = Conversation(project_id=project.id, title="t")
        session.add(conversation)
        session.flush()
        session.add(Message(conversation_id=conversation.id, role="user", content="q"))
        session.delete(project)
    with session_scope(engine) as session:
        assert session.scalars(select(Conversation)).all() == []
        assert session.scalars(select(Message)).all() == []
