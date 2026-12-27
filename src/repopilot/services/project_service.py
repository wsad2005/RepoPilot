"""项目服务：仓库导入、索引与查询的业务逻辑。

所有方法都接收一个活动会话 ``session``，由调用方（通常是 API 依赖）管理事务边界。
这样索引与项目记录的创建可以在同一个事务内完成，失败时一起回滚。
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from sqlalchemy import Select, or_, select
from sqlalchemy.orm import Session, aliased

from repopilot.config import Settings
from repopilot.core.paths import resolve_inside, resolve_root
from repopilot.db.models import CodeChunk, File, ImportEdge, Project, utcnow_iso
from repopilot.exceptions import ConflictError, NotFoundError
from repopilot.indexing.indexer import Indexer, IndexStats
from repopilot.indexing.python_parser import KIND_TEXT
from repopilot.indexing.scanner import Scanner
from repopilot.retrieval.fts import keyword_search


def _same_path(a: str | Path, b: str | Path) -> bool:
    """Windows 路径不区分大小写，比较目录是否相同时需要统一大小写。"""
    return os.path.normcase(str(a)) == os.path.normcase(str(b))


class ProjectService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _indexer(self) -> Indexer:
        s = self.settings
        return Indexer(
            Scanner(
                max_file_bytes=s.max_file_bytes,
                max_files=s.max_files,
                exclude_paths=[s.resolved_data_dir],
            ),
            text_chunk_lines=s.text_chunk_lines,
        )

    def _get_project(self, session: Session, project_id: int) -> Project:
        project = session.get(Project, project_id)
        if project is None:
            raise NotFoundError(f"项目不存在: {project_id}")
        return project

    @staticmethod
    def _project_by_root(session: Session, root: Path) -> Project | None:
        # 项目数量很少，逐个比较即可；目的是兼容大小写不同的同一目录
        return next(
            (p for p in session.scalars(select(Project)) if _same_path(p.root_path, root)), None
        )

    # ---------- 项目生命周期 ----------

    def import_project(
        self,
        session: Session,
        *,
        root_path: str,
        name: str | None = None,
        trust_code_execution: bool = False,
    ) -> Project:
        """导入目录并完成首次索引。项目记录与索引结果在同一事务内写入。"""
        root = resolve_root(root_path)
        if self._project_by_root(session, root) is not None:
            raise ConflictError(f"该目录已导入: {root}")
        project = Project(
            name=name or root.name,
            root_path=str(root),
            trust_code_execution=trust_code_execution,
        )
        session.add(project)
        session.flush()  # 取得项目 id，供索引器写入外键
        self._indexer().index(session, project, root)
        return project

    def reindex(self, session: Session, project_id: int) -> tuple[Project, IndexStats]:
        project = self._get_project(session, project_id)
        root = resolve_root(project.root_path)
        stats = self._indexer().index(session, project, root)
        return project, stats

    def list_projects(self, session: Session) -> list[Project]:
        return list(session.scalars(select(Project).order_by(Project.id)))

    def get_project(self, session: Session, project_id: int) -> Project:
        return self._get_project(session, project_id)

    def delete_project(self, session: Session, project_id: int) -> None:
        session.delete(self._get_project(session, project_id))

    def set_trust(self, session: Session, project_id: int, trusted: bool) -> Project:
        """开启或关闭“允许在该项目中运行 pytest / ruff”。只能由用户显式操作。"""
        project = self._get_project(session, project_id)
        project.trust_code_execution = trusted
        project.updated_at = utcnow_iso()
        return project

    # ---------- 文件 ----------

    def list_files(
        self,
        session: Session,
        project_id: int,
        *,
        prefix: str | None = None,
        suffix: str | None = None,
    ) -> list[File]:
        self._get_project(session, project_id)
        stmt: Select = select(File).where(File.project_id == project_id)
        if prefix:
            stmt = stmt.where(File.rel_path.startswith(prefix))
        if suffix:
            stmt = stmt.where(File.suffix == suffix.lower())
        return list(session.scalars(stmt.order_by(File.rel_path)))

    def file_tree(self, session: Session, project_id: int) -> dict:
        """由相对路径列表构造目录树，只包含已索引的文件。"""
        root: dict = {"name": "", "type": "dir", "children": []}
        for file in self.list_files(session, project_id):
            node = root
            *dirs, filename = file.rel_path.split("/")
            for part in dirs:
                children: list[dict] = node["children"]
                child = next((c for c in children if c["name"] == part), None)
                if child is None:
                    child = {"name": part, "type": "dir", "children": []}
                    children.append(child)
                node = child
            node["children"].append({"name": filename, "type": "file", "path": file.rel_path})
        return root

    def read_file(self, session: Session, project_id: int, rel_path: str) -> tuple[File, str, bool]:
        """读取已索引文件的内容。返回 (文件记录, 内容, 自上次索引后文件是否已变化)。

        路径必须通过安全校验，且必须出现在索引中：即使 .env 位于仓库内，也无法通过接口读取。
        """
        project = self._get_project(session, project_id)
        root = resolve_root(project.root_path)
        path = resolve_inside(root, rel_path)
        file = session.scalar(
            select(File).where(File.project_id == project_id, File.rel_path == rel_path)
        )
        if file is None:
            raise NotFoundError(f"文件未被索引: {rel_path}")
        raw = path.read_bytes()
        changed = hashlib.sha256(raw).hexdigest() != file.content_hash
        return file, raw.decode("utf-8-sig"), changed

    # ---------- 代码块与符号 ----------

    def list_chunks(
        self,
        session: Session,
        project_id: int,
        *,
        file: str | None = None,
        kind: str | None = None,
    ) -> list[CodeChunk]:
        self._get_project(session, project_id)
        stmt: Select = select(CodeChunk).where(CodeChunk.project_id == project_id)
        if file:
            stmt = stmt.join(File, CodeChunk.file_id == File.id).where(File.rel_path == file)
        if kind:
            stmt = stmt.where(CodeChunk.kind == kind)
        return list(session.scalars(stmt.order_by(CodeChunk.id)))

    def get_chunk(self, session: Session, project_id: int, chunk_id: int) -> CodeChunk:
        chunk = session.scalar(
            select(CodeChunk).where(CodeChunk.project_id == project_id, CodeChunk.id == chunk_id)
        )
        if chunk is None:
            raise NotFoundError(f"代码块不存在: {chunk_id}")
        return chunk

    def find_symbols(
        self,
        session: Session,
        project_id: int,
        *,
        q: str | None = None,
        kind: str | None = None,
    ) -> list[CodeChunk]:
        """按名称或全限定名的子串查找符号。文本块不是符号，不在结果中。"""
        self._get_project(session, project_id)
        stmt: Select = select(CodeChunk).where(
            CodeChunk.project_id == project_id, CodeChunk.kind != KIND_TEXT
        )
        if kind:
            stmt = stmt.where(CodeChunk.kind == kind)
        if q:
            pattern = f"%{q}%"
            stmt = stmt.where(
                or_(CodeChunk.name.ilike(pattern), CodeChunk.qualified_name.ilike(pattern))
            )
        return list(session.scalars(stmt.order_by(CodeChunk.qualified_name, CodeChunk.start_line)))

    def get_symbol(
        self,
        session: Session,
        project_id: int,
        qualified_name: str,
        *,
        start_line: int | None = None,
    ) -> list[CodeChunk]:
        """按全限定名取定义。同一文件内可能有多个同名定义，因此返回列表。"""
        self._get_project(session, project_id)
        stmt = select(CodeChunk).where(
            CodeChunk.project_id == project_id, CodeChunk.qualified_name == qualified_name
        )
        if start_line is not None:
            stmt = stmt.where(CodeChunk.start_line == start_line)
        return list(session.scalars(stmt.order_by(CodeChunk.start_line)))

    def list_imports(
        self, session: Session, project_id: int, *, file: str | None = None
    ) -> list[dict]:
        """列出导入关系。一次联表查询得到来源与目标路径。"""
        self._get_project(session, project_id)
        source, target = aliased(File), aliased(File)
        stmt = (
            select(ImportEdge, source.rel_path, target.rel_path)
            .join(source, ImportEdge.from_file_id == source.id)
            .outerjoin(target, ImportEdge.resolved_file_id == target.id)
            .where(ImportEdge.project_id == project_id)
        )
        if file:
            stmt = stmt.where(source.rel_path == file)
        return [
            {
                "id": edge.id,
                "from_file": from_path,
                "line": edge.line,
                "module": edge.module,
                "level": edge.level,
                "resolved_file": to_path,
            }
            for edge, from_path, to_path in session.execute(stmt.order_by(ImportEdge.id)).all()
        ]

    def search_references(
        self,
        session: Session,
        project_id: int,
        symbol: str,
        *,
        file: str | None = None,
        limit: int = 50,
    ) -> dict:
        """查找符号的定义、导入其所在文件的文件，以及提到该符号的代码块。

        定义按符号名精确匹配；引用通过全文检索按名称查找，因此也包括注释与文档字符串中的提及，
        以及名称以该符号开头的其他标识符（例如查 ``login`` 也会命中 ``user_login``）。
        ``file`` 非空时只在声明引用时保留该文件内的结果。
        """
        self._get_project(session, project_id)
        definition_stmt = (
            select(CodeChunk, File.rel_path)
            .join(File, CodeChunk.file_id == File.id)
            .where(
                CodeChunk.project_id == project_id,
                CodeChunk.name == symbol,
                CodeChunk.kind != KIND_TEXT,
            )
            .order_by(File.rel_path, CodeChunk.start_line)
        )
        definitions = session.execute(definition_stmt).all()
        definition_ids = {chunk.id for chunk, _ in definitions}
        definition_file_ids = {chunk.file_id for chunk, _ in definitions}

        importers: list[dict] = []
        if definition_file_ids:
            source = aliased(File)
            importer_stmt = (
                select(ImportEdge, source.rel_path)
                .join(source, ImportEdge.from_file_id == source.id)
                .where(
                    ImportEdge.project_id == project_id,
                    ImportEdge.resolved_file_id.in_(definition_file_ids),
                )
                .order_by(source.rel_path, ImportEdge.line)
            )
            importers = [
                {"file": rel_path, "line": edge.line, "module": edge.module}
                for edge, rel_path in session.execute(importer_stmt).all()
            ]

        usages: list[dict] = []
        for hit in keyword_search(session, project_id, symbol, limit=limit * 2):
            if hit.chunk_id in definition_ids or (file and hit.rel_path != file):
                continue
            usages.append(
                {
                    "file": hit.rel_path,
                    "start_line": hit.start_line,
                    "end_line": hit.end_line,
                    "kind": hit.kind,
                    "name": hit.name,
                    "qualified_name": hit.qualified_name,
                }
            )
            if len(usages) >= limit:
                break
        return {
            "symbol": symbol,
            "definitions": [
                {
                    "file": rel_path,
                    "kind": chunk.kind,
                    "name": chunk.name,
                    "qualified_name": chunk.qualified_name,
                    "start_line": chunk.start_line,
                    "end_line": chunk.end_line,
                }
                for chunk, rel_path in definitions
            ],
            "importers": importers[:limit],
            "usages": usages,
        }
