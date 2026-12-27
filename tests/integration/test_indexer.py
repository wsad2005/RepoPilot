"""索引器测试：全量索引、增量索引（新增 / 修改 / 删除）、导入解析、事务原子性。"""

import pytest
from sqlalchemy import func, select, text

from repopilot.db.models import CodeChunk, File, Project
from repopilot.db.session import create_db_engine, init_db, session_scope
from repopilot.indexing import indexer as indexer_module
from repopilot.indexing.indexer import Indexer
from repopilot.indexing.scanner import Scanner


def write(root, rel, content=""):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


@pytest.fixture
def repo(tmp_path):
    write(tmp_path, "pkg/__init__.py")
    write(
        tmp_path,
        "pkg/a.py",
        "import os\nfrom . import b\nfrom .missing import helper\n\n\ndef handle():\n    pass\n",
    )
    write(tmp_path, "pkg/b.py", "def store():\n    return 1\n")
    write(tmp_path, "broken.py", "def broken(:\n")
    write(tmp_path, "README.md", "# demo\n")
    write(tmp_path, ".env", "SECRET=1\n")
    write(tmp_path, "run.log", "log line\n")
    return tmp_path


@pytest.fixture
def env(tmp_path):
    # 故意把数据库放在被扫描目录之内，验证数据目录能被排除
    db_dir = tmp_path / "db"
    engine = create_db_engine(db_dir / "repopilot.db")
    init_db(engine)
    with session_scope(engine) as session:
        project = Project(name="demo", root_path=str(tmp_path / "repo"))
        session.add(project)
        session.commit()
        project_id = project.id
    indexer = Indexer(Scanner(exclude_paths=[db_dir]))
    return engine, project_id, indexer


def run(env, repo):
    engine, project_id, indexer = env
    with session_scope(engine) as session:
        project = session.get(Project, project_id)
        stats = indexer.index(session, project, repo)
        assert project.file_count == stats.added + stats.updated + stats.unchanged
        return stats


def file_paths(env) -> list[str]:
    with session_scope(env[0]) as session:
        return sorted(session.scalars(select(File.rel_path)))


def chunk_keys(env) -> dict[tuple[int, int], int]:
    """(文件 id, 起始行) -> 代码块 id。只返回普通值，避免会话关闭后访问失效的 ORM 对象。"""
    with session_scope(env[0]) as session:
        rows = session.execute(select(CodeChunk.file_id, CodeChunk.start_line, CodeChunk.id)).all()
        return {(f, s): i for f, s, i in rows}


def chunk_count(env) -> int:
    with session_scope(env[0]) as session:
        return session.scalar(select(func.count()).select_from(CodeChunk))


def chunks(env):
    with session_scope(env[0]) as session:
        rows = session.execute(
            text(
                "SELECT f.rel_path, c.kind, c.name, c.qualified_name, c.start_line, c.end_line "
                "FROM code_chunks c JOIN files f ON f.id = c.file_id "
                "ORDER BY f.rel_path, c.start_line"
            )
        ).all()
        return [tuple(r) for r in rows]


def fts_search(engine, query):
    with session_scope(engine[0]) as session:
        return [
            r[0]
            for r in session.execute(
                text(
                    "SELECT c.name FROM code_chunks_fts f "
                    "JOIN code_chunks c ON c.id = f.rowid "
                    "WHERE code_chunks_fts MATCH :q"
                ),
                {"q": query},
            )
        ]


def test_full_index(env, repo):
    stats = run(env, repo)

    assert (stats.added, stats.updated, stats.removed, stats.unchanged) == (5, 0, 0, 0)
    assert stats.fallback_files == 1  # broken.py 降级为文本切块
    assert stats.skipped == {"sensitive": 1, "unsupported": 1, "excluded_dir": 1}
    assert stats.duration_ms >= 0

    assert chunks(env) == [
        ("README.md", "text", None, None, 1, 1),
        ("broken.py", "text", None, None, 1, 1),
        ("pkg/a.py", "module", "a", "pkg.a", 1, 5),  # 头部块到第一个定义之前，含空行
        ("pkg/a.py", "function", "handle", "pkg.a.handle", 6, 7),
        ("pkg/b.py", "function", "store", "pkg.b.store", 1, 2),
    ]
    with session_scope(env[0]) as session:
        files = {f.rel_path: f for f in session.scalars(select(File))}
        assert files["broken.py"].parse_status == "fallback"
        assert files["pkg/a.py"].parse_status == "ok"
        assert len(files["pkg/a.py"].content_hash) == 64
        assert files["pkg/__init__.py"].suffix == ".py"
    assert fts_search(env, "store") == ["store"]

    with session_scope(env[0]) as session:
        project = session.get(Project, env[1])
        assert (project.file_count, project.chunk_count) == (5, 5)
        assert project.last_indexed_at is not None


def test_import_edges_are_resolved(env, repo):
    run(env, repo)
    with session_scope(env[0]) as session:
        rows = session.execute(
            text(
                "SELECT f.rel_path, e.module, e.level, t.rel_path AS target "
                "FROM import_edges e JOIN files f ON f.id = e.from_file_id "
                "LEFT JOIN files t ON t.id = e.resolved_file_id ORDER BY e.id"
            )
        ).all()
    assert [tuple(r) for r in rows] == [
        ("pkg/a.py", "os", 0, None),  # 标准库：保留记录，不解析
        ("pkg/a.py", "", 1, "pkg/b.py"),  # from . import b
        ("pkg/a.py", "missing", 1, None),  # from .missing import helper：项目内没有
    ]


def test_reindex_without_changes_is_a_noop(env, repo):
    run(env, repo)
    before = chunk_keys(env)
    stats = run(env, repo)
    assert (stats.added, stats.updated, stats.removed, stats.unchanged) == (0, 0, 0, 5)
    assert chunk_keys(env) == before  # 未重建代码块，id 保持不变


def test_modified_file_is_reparsed_and_fts_follows(env, repo):
    run(env, repo)
    write(repo, "pkg/b.py", "def retrieve():\n    return 2\n")
    stats = run(env, repo)

    assert (stats.added, stats.updated, stats.removed, stats.unchanged) == (0, 1, 0, 4)
    assert fts_search(env, "retrieve") == ["retrieve"]
    assert fts_search(env, "store") == []  # 旧内容已从全文索引移除
    assert ("pkg/b.py", "function", "retrieve", "pkg.b.retrieve", 1, 2) in chunks(env)


def test_new_file_is_added_and_old_edges_still_resolve(env, repo):
    run(env, repo)
    write(repo, "pkg/c.py", "from . import a\n\ndef extra():\n    pass\n")
    stats = run(env, repo)
    assert (stats.added, stats.updated, stats.removed, stats.unchanged) == (1, 0, 0, 5)
    with session_scope(env[0]) as session:
        edge = (
            session.execute(
                text(
                    "SELECT t.rel_path FROM import_edges e JOIN files f ON f.id = e.from_file_id "
                    "LEFT JOIN files t ON t.id = e.resolved_file_id WHERE f.rel_path = 'pkg/c.py'"
                )
            )
            .scalars()
            .all()
        )
    assert edge == ["pkg/a.py"]


def test_deleted_file_is_removed_and_incoming_edges_are_cleared(env, repo):
    run(env, repo)
    (repo / "pkg" / "b.py").unlink()
    stats = run(env, repo)

    assert (stats.added, stats.updated, stats.removed, stats.unchanged) == (0, 0, 1, 4)
    assert all(c[0] != "pkg/b.py" for c in chunks(env))
    assert fts_search(env, "store") == []
    with session_scope(env[0]) as session:
        project = session.get(Project, env[1])
        assert (project.file_count, project.chunk_count) == (4, 4)
        # a.py 的两条相对导入仍在，但都已无法解析到项目内文件
        dangling = session.execute(
            text(
                "SELECT e.module, e.resolved_file_id FROM import_edges e "
                "JOIN files f ON f.id = e.from_file_id "
                "WHERE f.rel_path = 'pkg/a.py' AND e.level = 1 "
                "ORDER BY e.id"
            )
        ).all()
        assert [tuple(r) for r in dangling] == [("", None), ("missing", None)]
        # b.py 自己发出的导入记录随文件一并删除（本例中 b.py 没有导入，恒为 0）
        b_edges = session.execute(
            text(
                "SELECT COUNT(*) FROM import_edges WHERE from_file_id NOT IN "
                "(SELECT id FROM files WHERE rel_path = 'pkg/a.py')"
            )
        ).scalar_one()
        assert b_edges == 0


def test_src_layout_module_names(env, tmp_path):
    src_repo = tmp_path / "src_repo"
    write(src_repo, "src/pkg/x.py", "import pkg.x\n\ndef go():\n    pass\n")
    run(env, src_repo)
    assert ("src/pkg/x.py", "function", "go", "pkg.x.go", 3, 4) in chunks(env)
    with session_scope(env[0]) as session:
        target = (
            session.execute(
                text(
                    "SELECT t.rel_path FROM import_edges e "
                    "LEFT JOIN files t ON t.id = e.resolved_file_id"
                )
            )
            .scalars()
            .one()
        )
    assert target == "src/pkg/x.py"


def test_empty_repository(env, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    stats = run(env, empty)
    assert (stats.added, stats.unchanged, stats.removed) == (0, 0, 0)


def test_failed_index_leaves_database_untouched(env, repo, monkeypatch):
    run(env, repo)
    write(repo, "pkg/new.py", "def fresh():\n    pass\n")
    before = file_paths(env)
    real_parse = indexer_module.parse_file

    def explode(rel_path, *args, **kwargs):
        if rel_path == "pkg/new.py":
            raise RuntimeError("simulated parser failure")
        return real_parse(rel_path, *args, **kwargs)

    monkeypatch.setattr(indexer_module, "parse_file", explode)
    engine, project_id, indexer = env
    with pytest.raises(RuntimeError), session_scope(engine) as session:
        indexer.index(session, session.get(Project, project_id), repo)

    # 事务已回滚：新文件没有留下任何痕迹
    assert file_paths(env) == before
    assert chunk_count(env) == 5  # 索引前的代码块数量
