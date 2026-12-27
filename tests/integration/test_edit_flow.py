"""代码修改流程的集成测试：生成 Diff → 确认 → 应用 → 恢复，以及每一步的安全约束。

重点覆盖：
- 未确认前不写文件；确认令牌绑定到用户看到的那一版 Diff
- 文件在确认之后发生变化时拒绝覆盖
- 应用失败与恢复失败都逐文件如实报告，不把部分成功当作全部成功
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import repopilot.edit.applier as applier_module
import repopilot.services.edit_service as edit_service_module
from conftest import SAMPLE_FILES
from repopilot.db.models import AgentRun
from repopilot.db.session import session_scope

AUTH = "shop/auth.py"
USERS = "shop/users.py"
UTILS = "shop/utils.py"
TOKEN_LINE = "        return create_session_token(user.id)"


def git(*args: str, cwd) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def init_git(root) -> None:
    git("init", "-b", "main", cwd=root)
    git("add", "-A", cwd=root)
    git("-c", "commit.gpgsign=false", "commit", "-m", "init", cwd=root)


def read(root, rel_path: str) -> bytes:
    return (root / rel_path).read_bytes()


def create(client: TestClient, project_id: int, changes: list[dict], **extra) -> dict:
    body = {"plan": "把登录改成返回令牌对象", "changes": changes, **extra}
    response = client.post(f"/api/projects/{project_id}/changesets", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def edit(path: str, old_text: str, new_text: str) -> dict:
    return {"path": path, "edits": [{"old_text": old_text, "new_text": new_text}]}


def auth_edit() -> dict:
    """对示例仓库 auth.py 的一处唯一匹配的修改。"""
    return edit(AUTH, TOKEN_LINE, "        return issue_token(user.id)")


def users_edit() -> dict:
    return edit(
        USERS,
        "def get_user_by_name(username: str):",
        "def get_user_by_name(username: str, default=None):",
    )


def utils_edit() -> dict:
    return edit(UTILS, "import re\n", "import re\nimport typing\n")


def apply(client: TestClient, changeset: dict, **extra):
    return client.post(
        f"/api/changesets/{changeset['id']}/apply",
        json={"confirm_token": changeset["confirm_token"], **extra},
    )


# ---------- 生成 Diff ----------


def test_creating_a_changeset_writes_nothing_and_returns_the_diff(
    app_client, sample_project_id, sample_repo
):
    before = read(sample_repo, AUTH)
    body = create(app_client, sample_project_id, [auth_edit()], title="登录返回令牌")
    assert body["status"] == "pending" and body["title"] == "登录返回令牌"
    assert body["run_id"] is None and body["applied_at"] is None and body["error"] is None
    assert len(body["confirm_token"]) >= 24
    assert read(sample_repo, AUTH) == before  # 未确认前不写文件
    assert [f["rel_path"] for f in body["files"]] == [AUTH]
    file = body["files"][0]
    assert (file["additions"], file["deletions"]) == (1, 1)
    assert f"-{TOKEN_LINE}" in file["diff_text"]
    assert "+        return issue_token(user.id)" in file["diff_text"]
    assert "def login" in file["old_content"] and "issue_token" in file["new_content"]
    assert file["old_hash"] != file["new_hash"] and file["backup_path"] is None
    # 详情接口返回同样的内容
    assert app_client.get(f"/api/changesets/{body['id']}").json() == body


def test_whole_file_content_mode_and_default_title(app_client, sample_project_id):
    new_content = SAMPLE_FILES[UTILS].replace("def slugify", "def slugify_text")
    body = create(app_client, sample_project_id, [{"path": UTILS, "new_content": new_content}])
    assert body["title"] == "修改 1 个文件"
    assert (body["files"][0]["additions"], body["files"][0]["deletions"]) == (1, 1)


@pytest.mark.parametrize(
    "changes",
    [
        [{"path": AUTH}],  # 既没有 edits 也没有 new_content
        [{"path": AUTH, "edits": [{"old_text": "a", "new_text": "b"}], "new_content": "x"}],
        [{"path": AUTH, "edits": []}],
    ],
)
def test_change_must_use_exactly_one_mode(app_client, sample_project_id, changes):
    response = app_client.post(
        f"/api/projects/{sample_project_id}/changesets", json={"plan": "p", "changes": changes}
    )
    assert response.status_code == 400 and response.json()["error"]["code"] == "invalid_argument"


def test_edits_must_match_exactly_once(app_client, sample_project_id):
    ambiguous = edit(AUTH, "    return None", "    return MISSING")
    response = app_client.post(
        f"/api/projects/{sample_project_id}/changesets", json={"plan": "p", "changes": [ambiguous]}
    )
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "edit_error" and error["details"]["reason"] == "ambiguous"
    assert error["details"]["count"] == 2
    missing = edit(AUTH, "这段文字不存在", "x")
    response = app_client.post(
        f"/api/projects/{sample_project_id}/changesets", json={"plan": "p", "changes": [missing]}
    )
    assert response.json()["error"]["details"]["reason"] == "not_found"


def test_noop_and_unindexed_and_unsafe_changes_are_rejected(
    app_client, sample_project_id, sample_repo
):
    (sample_repo / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (sample_repo / "latin.py").write_bytes(b"x = '\xe9'\n")  # 非 UTF-8
    app_client.post(f"/api/projects/{sample_project_id}/reindex")
    for change, code in (
        (edit(AUTH, TOKEN_LINE, TOKEN_LINE), "edit_error"),  # 没有变化
        ({"path": ".env", "new_content": "SECRET=2\n"}, "edit_error"),  # 未被索引
        ({"path": "latin.py", "new_content": "x = 'e'\n"}, "edit_error"),  # 非 UTF-8
        ({"path": "../outside.txt", "new_content": "x"}, "path_not_allowed"),
        ({"path": "shop/../README.md", "new_content": "x"}, "path_not_allowed"),
        ({"path": "C:/Windows/win.ini", "new_content": "x"}, "path_not_allowed"),
    ):
        response = app_client.post(
            f"/api/projects/{sample_project_id}/changesets", json={"plan": "p", "changes": [change]}
        )
        assert response.status_code in (400, 403), response.text
        assert response.json()["error"]["code"] == code, change
    assert not (sample_repo.parent / "outside.txt").exists()


def test_same_file_twice_and_empty_plan_are_rejected(app_client, sample_project_id):
    response = app_client.post(
        f"/api/projects/{sample_project_id}/changesets",
        json={"plan": " ", "changes": [auth_edit()]},
    )
    assert response.status_code == 400
    response = app_client.post(
        f"/api/projects/{sample_project_id}/changesets",
        json={"plan": "p", "changes": [auth_edit(), edit(AUTH, "def login(", "def sign_in(")]},
    )
    assert response.status_code == 400 and "多次" in response.json()["error"]["message"]


# ---------- 确认与应用 ----------


def test_apply_requires_the_token_that_belongs_to_this_changeset(
    app_client, sample_project_id, sample_repo
):
    before = read(sample_repo, AUTH)
    changeset = create(app_client, sample_project_id, [auth_edit()])
    for body, code in (
        ({}, "invalid_argument"),  # 缺少令牌字段
        ({"confirm_token": ""}, "invalid_argument"),
        ({"confirm_token": "wrong-token"}, "invalid_confirm_token"),
    ):
        response = app_client.post(f"/api/changesets/{changeset['id']}/apply", json=body)
        assert response.status_code == 400, response.text
        assert response.json()["error"]["code"] == code
    # 另一个变更集的令牌同样无效：确认绑定到用户看到的那一版 Diff
    other = create(app_client, sample_project_id, [utils_edit()])
    response = app_client.post(
        f"/api/changesets/{changeset['id']}/apply", json={"confirm_token": other["confirm_token"]}
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_confirm_token"
    assert read(sample_repo, AUTH) == before
    assert app_client.get(f"/api/changesets/{changeset['id']}").json()["status"] == "pending"


def test_apply_writes_files_backs_up_and_records_the_result(
    app_client, sample_project_id, sample_repo
):
    before = read(sample_repo, AUTH)
    changeset = create(app_client, sample_project_id, [auth_edit(), users_edit()])
    response = apply(app_client, changeset)
    assert response.status_code == 200, response.text
    applied = response.json()
    assert applied["status"] == "applied" and applied["applied_at"] and applied["backup_dir"]
    assert applied["error"] is None
    assert "issue_token(user.id)" in read(sample_repo, AUTH).decode("utf-8")
    assert "username: str" in read(sample_repo, USERS).decode("utf-8")
    # 备份保留原内容，目录结构与仓库一致
    backup_auth = next(f["backup_path"] for f in applied["files"] if f["rel_path"] == AUTH)
    assert Path(backup_auth).read_bytes() == before
    assert Path(backup_auth).is_relative_to(Path(applied["backup_dir"]))
    # 没有残留的临时文件
    assert not list(sample_repo.rglob("*.repopilot-*.tmp"))
    assert applied["files"][0]["old_hash"] != applied["files"][0]["new_hash"]


def test_apply_keeps_crlf_and_bom(app_client, sample_repo):
    # 索引前把文件改成 CRLF + BOM，确认写回时保留原有风格
    crlf = SAMPLE_FILES[UTILS].replace("\n", "\r\n").encode("utf-8")
    (sample_repo / UTILS).write_bytes(b"\xef\xbb\xbf" + crlf)
    response = app_client.post("/api/projects", json={"root_path": str(sample_repo)})
    project_id = response.json()["id"]
    # 模型给出的多行原文用 LF；匹配时忽略换行风格
    changeset = create(app_client, project_id, [utils_edit()])
    assert changeset["files"][0]["additions"] == 1
    response = apply(app_client, changeset)
    assert response.status_code == 200, response.text
    written = read(sample_repo, UTILS)
    assert written.startswith(b"\xef\xbb\xbf")
    assert b"import typing\r\n" in written
    # 所有换行都是 CRLF，没有混入单独的 LF
    assert written.replace(b"\r\n", b"").count(b"\n") == 0


def test_second_apply_is_rejected(app_client, sample_project_id):
    changeset = create(app_client, sample_project_id, [auth_edit()])
    assert apply(app_client, changeset).status_code == 200
    response = apply(app_client, changeset)
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "changeset_state_conflict"
    assert error["details"] == {"status": "applied", "required": "pending"}


def test_file_changed_after_confirmation_is_not_overwritten(
    app_client, sample_project_id, sample_repo
):
    changeset = create(app_client, sample_project_id, [auth_edit(), utils_edit()])
    # 用户在确认后、应用前手动改了其中一个文件
    (sample_repo / UTILS).write_text("import datetime\nimport re\n# 手工修改\n", encoding="utf-8")
    response = apply(app_client, changeset)
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "stale_changeset"
    assert error["details"]["files"] == [{"path": UTILS, "reason": "changed"}]
    assert "重新生成" in error["message"]
    # 两个文件都没有被改动（示例仓库统一用 LF 写入），变更集仍是 pending（可以放弃或重新生成）
    assert read(sample_repo, AUTH) == SAMPLE_FILES[AUTH].encode("utf-8")
    assert app_client.get(f"/api/changesets/{changeset['id']}").json()["status"] == "pending"


def test_file_deleted_after_confirmation_is_reported_as_stale(
    app_client, sample_project_id, sample_repo
):
    changeset = create(app_client, sample_project_id, [utils_edit()])
    (sample_repo / UTILS).unlink()
    response = apply(app_client, changeset)
    assert response.status_code == 409
    assert response.json()["error"]["details"]["files"] == [{"path": UTILS, "reason": "not_found"}]


def test_dirty_worktree_requires_explicit_confirmation(app_client, sample_repo):
    init_git(sample_repo)
    response = app_client.post("/api/projects", json={"root_path": str(sample_repo)})
    project_id = response.json()["id"]
    assert app_client.get(f"/api/projects/{project_id}/git/status").json() == {
        "is_repo": True,
        "clean": True,
        "dirty_paths": [],
        "error": None,
    }
    (sample_repo / "README.md").write_text("# 手工改动\n", encoding="utf-8")
    status = app_client.get(f"/api/projects/{project_id}/git/status").json()
    assert status["clean"] is False and status["dirty_paths"] == ["README.md"]
    changeset = create(app_client, project_id, [auth_edit()])
    response = apply(app_client, changeset)
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "dirty_worktree" and error["details"]["dirty_paths"] == ["README.md"]
    assert read(sample_repo, AUTH) == SAMPLE_FILES[AUTH].encode("utf-8")
    # 勾选确认后可以应用
    response = apply(app_client, changeset, confirm_dirty_worktree=True)
    assert response.status_code == 200 and response.json()["status"] == "applied"


def test_git_status_outside_a_repository(app_client, sample_project_id):
    status = app_client.get(f"/api/projects/{sample_project_id}/git/status").json()
    assert status == {"is_repo": False, "clean": True, "dirty_paths": [], "error": None}


def test_reject(app_client, sample_project_id, sample_repo):
    before = read(sample_repo, AUTH)
    changeset = create(app_client, sample_project_id, [auth_edit()])
    response = app_client.post(f"/api/changesets/{changeset['id']}/reject")
    assert response.status_code == 200 and response.json()["status"] == "rejected"
    assert read(sample_repo, AUTH) == before
    assert apply(app_client, changeset).status_code == 409
    assert app_client.post(f"/api/changesets/{changeset['id']}/reject").status_code == 409
    assert app_client.post(f"/api/changesets/{changeset['id']}/rollback").status_code == 409


# ---------- 恢复 ----------


def test_rollback_restores_original_content(app_client, sample_project_id, sample_repo):
    before_auth, before_users = read(sample_repo, AUTH), read(sample_repo, USERS)
    changeset = create(app_client, sample_project_id, [auth_edit(), users_edit()])
    assert apply(app_client, changeset).status_code == 200
    assert read(sample_repo, AUTH) != before_auth
    response = app_client.post(f"/api/changesets/{changeset['id']}/rollback")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "rolled_back" and body["error"] is None
    assert read(sample_repo, AUTH) == before_auth and read(sample_repo, USERS) == before_users
    assert app_client.post(f"/api/changesets/{changeset['id']}/rollback").status_code == 409
    assert apply(app_client, changeset).status_code == 409  # 已恢复的变更集不能再应用


def test_rollback_skips_files_modified_after_apply(app_client, sample_project_id, sample_repo):
    before = read(sample_repo, AUTH)
    changeset = create(app_client, sample_project_id, [auth_edit(), utils_edit()])
    assert apply(app_client, changeset).status_code == 200
    (sample_repo / UTILS).write_bytes("# 用户之后的修改\n".encode())
    response = app_client.post(f"/api/changesets/{changeset['id']}/rollback")
    assert response.status_code == 200, response.text
    body = response.json()
    # 不把部分完成当作全部成功：状态仍是 applied，并逐文件说明
    assert body["status"] == "applied"
    assert body["error"]["code"] == "rollback_partial"
    statuses = {f["path"]: f["status"] for f in body["error"]["files"]}
    assert statuses == {AUTH: "restored", UTILS: "skipped_modified"}
    assert read(sample_repo, AUTH) == before
    assert read(sample_repo, UTILS) == "# 用户之后的修改\n".encode()
    # 用户放弃自己的修改（文件回到应用后的内容）后再次恢复即可完成
    applied_utils = next(f for f in changeset["files"] if f["rel_path"] == UTILS)["new_content"]
    (sample_repo / UTILS).write_bytes(applied_utils.encode())
    response = app_client.post(f"/api/changesets/{changeset['id']}/rollback")
    assert response.json()["status"] == "rolled_back"
    assert read(sample_repo, UTILS).startswith(b"import datetime")


def test_rollback_failure_is_reported_per_file_and_can_be_retried(
    app_client, sample_project_id, sample_repo
):
    before = read(sample_repo, AUTH)
    changeset = create(app_client, sample_project_id, [auth_edit(), utils_edit()])
    applied = apply(app_client, changeset).json()
    backup_utils = next(f["backup_path"] for f in applied["files"] if f["rel_path"] == UTILS)
    Path(backup_utils).unlink()  # 模拟备份损坏 / 丢失
    response = app_client.post(f"/api/changesets/{changeset['id']}/rollback")
    assert response.status_code == 500
    error = response.json()["error"]
    assert error["code"] == "rollback_failed"
    statuses = {f["path"]: f["status"] for f in error["details"]["files"]}
    assert statuses == {AUTH: "restored", UTILS: "restore_failed"}
    failed = next(f for f in error["details"]["files"] if f["path"] == UTILS)
    assert "备份文件不存在" in failed["error"]
    # 服务端记录与响应一致：auth 已恢复，utils 仍是新内容，变更集保持 applied 以便重试
    body = app_client.get(f"/api/changesets/{changeset['id']}").json()
    assert body["status"] == "applied" and body["error"]["code"] == "rollback_failed"
    assert read(sample_repo, AUTH) == before
    assert b"import typing" in read(sample_repo, UTILS)


# ---------- 应用失败 ----------


def test_apply_failure_restores_written_files_and_reports_every_file(
    app_client, sample_project_id, sample_repo, monkeypatch
):
    before = {p: read(sample_repo, p) for p in (AUTH, USERS, UTILS)}
    changeset = create(app_client, sample_project_id, [auth_edit(), users_edit(), utils_edit()])
    real_applier = edit_service_module.Applier

    def failing_applier(self, root):
        def writer(path, data):
            if path.name.startswith("users.py"):
                raise PermissionError(13, "模拟文件被占用")
            path.write_bytes(data)

        return real_applier(root=root, backup_root=self.backup_root, writer=writer)

    monkeypatch.setattr(edit_service_module.EditService, "_applier", failing_applier)
    response = apply(app_client, changeset)
    assert response.status_code == 500
    error = response.json()["error"]
    assert error["code"] == "apply_failed"
    files = {f["path"]: f for f in error["details"]["files"]}
    # 第一个文件已写入后失败 → 从备份恢复；第二个写入失败；第三个尚未写入
    assert files[AUTH]["status"] == "restored"
    assert files[USERS]["status"] == "write_failed"
    assert "模拟文件被占用" in files[USERS]["error"]
    assert files[UTILS]["status"] == "unchanged"
    assert error["details"]["summary"] == {"restored": 1, "write_failed": 1, "unchanged": 1}
    # 磁盘上没有任何文件被改动
    assert {p: read(sample_repo, p) for p in (AUTH, USERS, UTILS)} == before
    body = app_client.get(f"/api/changesets/{changeset['id']}").json()
    assert body["status"] == "failed"
    assert {f["path"]: f["status"] for f in body["error"]["files"]} == {
        AUTH: "restored",
        USERS: "write_failed",
        UTILS: "unchanged",
    }
    # 失败的变更集不能再次应用，也不能恢复
    assert apply(app_client, changeset).status_code == 409
    assert app_client.post(f"/api/changesets/{changeset['id']}/rollback").status_code == 409


def test_backup_failure_writes_nothing_and_keeps_the_changeset_pending(
    app_client, sample_project_id, sample_repo, monkeypatch
):
    before = read(sample_repo, AUTH)
    changeset = create(app_client, sample_project_id, [auth_edit()])

    def failing_copy(*_args, **_kwargs):
        raise OSError(28, "模拟磁盘已满")

    monkeypatch.setattr(applier_module.shutil, "copyfile", failing_copy)
    response = apply(app_client, changeset)
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "backup_failed"
    assert read(sample_repo, AUTH) == before
    body = app_client.get(f"/api/changesets/{changeset['id']}").json()
    assert body["status"] == "pending"
    assert body["error"]["files"][0]["status"] == "backup_failed"
    monkeypatch.undo()
    # 备份恢复可用后可以直接重试
    assert apply(app_client, changeset).status_code == 200


# ---------- 列表与关联 ----------


def test_changesets_can_be_listed_and_filtered_by_run(app_client, sample_project_id):
    with session_scope(app_client.app.state.engine) as session:
        run = AgentRun(project_id=sample_project_id, task="t", status="done")
        session.add(run)
        session.flush()
        run_id = run.id
    first = create(app_client, sample_project_id, [auth_edit()])
    # 变更集可以在创建时关联到同一项目的任务
    second = app_client.post(
        f"/api/projects/{sample_project_id}/changesets",
        json={"plan": "p", "title": "来自任务", "changes": [utils_edit()], "run_id": run_id},
    )
    assert second.status_code == 201, second.text
    second = second.json()
    assert second["run_id"] == run_id
    listing = app_client.get(f"/api/projects/{sample_project_id}/changesets").json()
    assert [c["id"] for c in listing] == [second["id"], first["id"]]
    only_run = app_client.get(
        f"/api/projects/{sample_project_id}/changesets", params={"run_id": run_id}
    ).json()
    assert [c["id"] for c in only_run] == [second["id"]]
    assert app_client.get("/api/projects/9999/changesets").status_code == 404
    # 关联不存在的任务：拒绝；未知字段：按参数错误拒绝，而不是静默忽略
    missing = app_client.post(
        f"/api/projects/{sample_project_id}/changesets",
        json={"plan": "p", "changes": [utils_edit()], "run_id": 9999},
    )
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "not_found"
    unknown = app_client.post(
        f"/api/projects/{sample_project_id}/changesets",
        json={"plan": "p", "changes": [utils_edit()], "force": True},
    )
    assert unknown.status_code == 400
    assert unknown.json()["error"]["code"] == "invalid_argument"
    assert unknown.json()["error"]["details"]["errors"][0]["field"].endswith("force")


def test_changeset_for_missing_project_or_id_is_404(app_client):
    assert app_client.get("/api/changesets/9999").status_code == 404
    response = app_client.post(
        "/api/projects/9999/changesets", json={"plan": "p", "changes": [auth_edit()]}
    )
    assert response.status_code == 404
    assert (
        app_client.post("/api/changesets/9999/apply", json={"confirm_token": "x"}).status_code
        == 404
    )


def test_deleting_project_removes_its_changesets(app_client, sample_project_id):
    changeset = create(app_client, sample_project_id, [auth_edit()])
    assert app_client.delete(f"/api/projects/{sample_project_id}").status_code == 204
    assert app_client.get(f"/api/changesets/{changeset['id']}").status_code == 404
