"""索引器：把扫描与解析结果写入数据库，并按文件哈希做增量更新。

一次 index() 调用的全部数据库写入都在调用方提供的事务内完成，失败时整体回滚。
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from repopilot.core.paths import module_name_from_relpath
from repopilot.db.models import CodeChunk, File, ImportEdge, Project, utcnow_iso
from repopilot.indexing.import_resolver import resolve_import
from repopilot.indexing.parser import PARSE_FALLBACK, parse_file
from repopilot.indexing.python_parser import ImportData
from repopilot.indexing.scanner import Scanner
from repopilot.logging_config import get_logger

_logger = get_logger(__name__)
_SRC_DIR = "src"


@dataclass
class IndexStats:
    added: int = 0
    updated: int = 0
    removed: int = 0
    unchanged: int = 0
    # 语法错误而降级为文本切块的文件数
    fallback_files: int = 0
    # 扫描阶段跳过的文件：原因 -> 数量
    skipped: dict[str, int] = field(default_factory=dict)
    duration_ms: int = 0


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _detect_src_root(rel_paths: list[str]) -> str | None:
    """存在 ``src/`` 且其中直接有 Python 文件时，视为 src 布局。"""
    return (
        _SRC_DIR
        if any(p.startswith(f"{_SRC_DIR}/") and p.endswith(".py") for p in rel_paths)
        else None
    )


class Indexer:
    def __init__(self, scanner: Scanner, *, text_chunk_lines: int = 80) -> None:
        self.scanner = scanner
        self.text_chunk_lines = text_chunk_lines

    def index(self, session: Session, project: Project, root: Path) -> IndexStats:
        """对项目做一次全量扫描加增量写入。调用方负责事务与项目对象的生命周期。

        增量判定依据是文件内容的 sha256，与修改时间无关：git 切换分支导致的
        mtime 变化不会触发重新解析。
        """
        started = time.perf_counter()
        stats = IndexStats()
        scan = self.scanner.scan(root)
        stats.skipped = dict(scan.skipped)

        existing = {
            f.rel_path: f
            for f in session.scalars(select(File).where(File.project_id == project.id))
        }
        scanned_paths = {f.rel_path for f in scan.files}
        src_root = _detect_src_root(list(scanned_paths))
        # 相对路径 -> 文件 id，供导入解析使用；同时覆盖未变化的旧文件与新写入的文件
        path_to_id = {path: f.id for path, f in existing.items()}
        pending_imports: list[tuple[File, list[ImportData]]] = []

        for scanned in scan.files:
            current = existing.get(scanned.rel_path)
            if current is not None and current.content_hash == scanned.content_hash:
                stats.unchanged += 1
                continue
            if current is None:
                stats.added += 1
                current = File(
                    project_id=project.id,
                    rel_path=scanned.rel_path,
                    suffix=scanned.suffix,
                    size_bytes=scanned.size_bytes,
                    content_hash=scanned.content_hash,
                )
                session.add(current)
            else:
                stats.updated += 1
                # 清掉旧代码块与该文件旧的导入记录；全文索引由触发器同步
                session.execute(delete(CodeChunk).where(CodeChunk.file_id == current.id))
                session.execute(delete(ImportEdge).where(ImportEdge.from_file_id == current.id))

            parsed = parse_file(
                scanned.rel_path,
                scanned.suffix,
                scanned.text,
                module_path=module_name_from_relpath(scanned.rel_path, src_root=src_root),
                max_lines=self.text_chunk_lines,
            )
            stats.fallback_files += parsed.parse_status == PARSE_FALLBACK
            current.suffix = scanned.suffix
            current.size_bytes = scanned.size_bytes
            current.content_hash = scanned.content_hash
            current.parse_status = parsed.parse_status
            current.indexed_at = utcnow_iso()
            session.flush()  # 所有非空字段就绪后写入，并取得文件 id
            session.add_all(
                CodeChunk(
                    project_id=project.id,
                    file_id=current.id,
                    lang=parsed.lang,
                    kind=chunk.kind,
                    name=chunk.name,
                    qualified_name=chunk.qualified_name,
                    start_line=chunk.start_line,
                    end_line=chunk.end_line,
                    content=chunk.content,
                    content_hash=_content_hash(chunk.content),
                    signature=chunk.signature,
                    docstring=chunk.docstring,
                    parent=chunk.parent,
                )
                for chunk in parsed.analysis.chunks
            )
            if parsed.analysis.imports:
                pending_imports.append((current, parsed.analysis.imports))
            path_to_id[scanned.rel_path] = current.id

        # 已不存在的文件：级联删除其代码块与导入记录；指向它的导入边被置空
        removed_ids = [f.id for path, f in existing.items() if path not in scanned_paths]
        if removed_ids:
            session.execute(delete(File).where(File.id.in_(removed_ids)))
            stats.removed = len(removed_ids)

        # 导入解析放在所有文件入库之后，这样新增文件之间的相互引用也能解析到
        for file_, imports in pending_imports:
            session.add_all(
                ImportEdge(
                    project_id=project.id,
                    from_file_id=file_.id,
                    line=imp.line,
                    module=imp.module,
                    level=imp.level,
                    resolved_file_id=path_to_id.get(
                        resolve_import(imp, file_.rel_path, scanned_paths) or ""
                    ),
                )
                for imp in imports
            )

        now = utcnow_iso()
        project.last_indexed_at = now
        project.updated_at = now
        project.file_count = len(scanned_paths)
        project.chunk_count = session.scalar(
            select(func.count()).select_from(CodeChunk).where(CodeChunk.project_id == project.id)
        )
        stats.duration_ms = int((time.perf_counter() - started) * 1000)
        _logger.info(
            "索引完成 project_id=%s 新增=%d 更新=%d 删除=%d 未变化=%d 耗时=%dms",
            project.id,
            stats.added,
            stats.updated,
            stats.removed,
            stats.unchanged,
            stats.duration_ms,
        )
        return stats
