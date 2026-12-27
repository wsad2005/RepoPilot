"""多轮问答的集成测试：用按剧本回复的假模型，验证检索 → 提示词 → 引用 → 保存的完整链路。

假模型只验证程序自身的逻辑（上下文组装、引用替换、历史裁剪、持久化），
不代表真实模型的回答质量。
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient

from repopilot.config import Settings
from repopilot.exceptions import LLMRateLimitError
from repopilot.llm.client import ChatResult
from repopilot.main import create_app
from support import ScriptedLLM, reply

LOGIN_LOCATION = "shop/auth.py:16-23"


@dataclass
class Chat:
    client: TestClient
    llm: ScriptedLLM
    project_id: int


def make_client(tmp_path, llm, **settings_overrides) -> TestClient:
    settings = Settings(
        repopilot_data_dir=tmp_path / "data",
        _env_file=None,
        llm_api_key="sk-test",
        llm_base_url="https://llm.example.com/v1",
        llm_model="test-model",
        **settings_overrides,
    )
    return TestClient(create_app(settings, llm_client=llm))


@pytest.fixture
def chat(tmp_path, sample_repo) -> Chat:
    llm = ScriptedLLM([])
    with make_client(tmp_path, llm) as client:
        project_id = client.post("/api/projects", json={"root_path": str(sample_repo)}).json()["id"]
        yield Chat(client, llm, project_id)


def new_conversation(chat: Chat, **body) -> int:
    response = chat.client.post(f"/api/projects/{chat.project_id}/conversations", json=body)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def ask(chat: Chat, conversation_id: int, content: str, *, status: int = 200):
    response = chat.client.post(
        f"/api/conversations/{conversation_id}/messages", json={"content": content}
    )
    assert response.status_code == status, response.text
    return response.json()


# ---------- 问答 ----------


def test_answer_cites_real_code_locations(chat):
    cid = new_conversation(chat)
    chat.llm.replies.append(reply("登录逻辑在 [C1] 中实现。"))
    body = ask(chat, cid, "login 在哪里实现")
    assert body["answer"] == f"登录逻辑在 [{LOGIN_LOCATION}] 中实现。"
    assert body["retrieval_mode"] == "keyword"
    assert body["warnings"] == []
    citation = body["citations"][0]
    assert (citation["label"], citation["rel_path"], citation["start_line"]) == (
        "C1",
        "shop/auth.py",
        16,
    )
    assert citation["chunk_id"] == body["context_chunks"][0]
    assert (body["prompt_tokens"], body["completion_tokens"]) == (100, 20)


def test_prompt_contains_system_rules_evidence_and_question(chat):
    cid = new_conversation(chat)
    chat.llm.replies.append(reply("好的 [C1]"))
    ask(chat, cid, "hash_password 是做什么的")
    system, user = chat.llm.calls[0]
    assert system["role"] == "system"
    # 提示词要求模型只依据证据回答，并用标签引用
    assert "只依据" in system["content"] and "[C1]" in system["content"]
    assert user["role"] == "user" and user["content"].startswith("hash_password 是做什么的")
    assert "[C1] shop/auth.py:11-13 (function hash_password)" in user["content"]
    assert "def hash_password(password: str, salt: str) -> str:" in user["content"]


def test_citations_are_deduplicated_in_order_of_first_appearance(chat):
    cid = new_conversation(chat)
    chat.llm.replies.append(reply("见 [C2]，再对比 [C1]，然后回到 [C2]。"))
    body = ask(chat, cid, "login hash_password")
    assert [c["label"] for c in body["citations"]] == ["C2", "C1"]
    assert body["answer"].count("[shop/") == 3  # 每处标签都被替换成真实位置


def test_citation_to_a_label_that_was_not_provided_is_flagged(chat):
    cid = new_conversation(chat)
    chat.llm.replies.append(reply("相关代码在 [C99] 中。"))
    body = ask(chat, cid, "login")
    # 模型编造了一个不存在的片段标签：无法映射成真实位置，原文保留并明确提示
    assert body["answer"] == "相关代码在 [C99] 中。"
    assert body["citations"] == []
    assert [w["code"] for w in body["warnings"]] == ["unknown_citation"]
    assert "C99" in body["warnings"][0]["message"]


def test_question_with_no_evidence_tells_the_model_so(chat):
    cid = new_conversation(chat)
    chat.llm.replies.append(reply("根据现有代码无法确定。"))
    body = ask(chat, cid, "zzzz_no_such_token")
    assert body["context_chunks"] == [] and body["citations"] == []
    user_prompt = chat.llm.calls[0][-1]["content"]
    assert "没有在代码库中找到" in user_prompt
    assert "关键词检索无法理解自然语言" in user_prompt  # 不把“没搜到”说成“代码不存在”


def test_messages_are_persisted_with_evidence_and_citations(chat):
    cid = new_conversation(chat)
    chat.llm.replies.append(reply("见 [C1]。"))
    body = ask(chat, cid, "login")
    messages = chat.client.get(f"/api/conversations/{cid}/messages").json()
    assert [m["role"] for m in messages] == ["user", "assistant"]
    user_message, assistant_message = messages
    assert user_message["content"] == "login"
    assert user_message["retrieval_mode"] == "keyword"
    assert user_message["context_chunks"] == body["context_chunks"]
    assert user_message["citations"] == []
    assert assistant_message["content"] == f"见 [{LOGIN_LOCATION}]。"
    assert assistant_message["citations"] == body["citations"]
    assert assistant_message["context_chunks"] == []
    # 会话标题取自第一个问题
    assert chat.client.get(f"/api/conversations/{cid}").json()["title"] == "login"


# ---------- 多轮对话 ----------


def test_previous_turns_are_sent_as_history(chat):
    cid = new_conversation(chat)
    chat.llm.replies.extend([reply("登录在 [C1]。"), reply("登出在 [C1]。")])
    ask(chat, cid, "login")
    ask(chat, cid, "logout")
    roles = [m["role"] for m in chat.llm.calls[1]]
    assert roles == ["system", "user", "assistant", "user"]
    # 历史里的回答是替换过引用的最终文本，而不是模型原始输出
    assert chat.llm.calls[1][2]["content"] == f"登录在 [{LOGIN_LOCATION}]。"
    assert chat.llm.calls[1][3]["content"].startswith("logout")
    assert len(chat.client.get(f"/api/conversations/{cid}/messages").json()) == 4


def test_history_is_trimmed_to_budget_keeping_latest_whole_turn(tmp_path, sample_repo):
    # 预算只够放最新的一轮：更早的问答不再发给模型
    llm = ScriptedLLM([])
    with make_client(tmp_path, llm, history_max_chars=300) as client:
        pid = client.post("/api/projects", json={"root_path": str(sample_repo)}).json()["id"]
        cid = client.post(f"/api/projects/{pid}/conversations", json={}).json()["id"]
        llm.replies.extend([reply("一" * 200), reply("二" * 200), reply("三")])
        for question in ("order", "cart", "login"):
            assert (
                client.post(
                    f"/api/conversations/{cid}/messages", json={"content": question}
                ).status_code
                == 200
            )
        latest_call = llm.calls[-1]
        assert [m["role"] for m in latest_call] == ["system", "user", "assistant", "user"]
        assert latest_call[1]["content"] == "cart" and latest_call[2]["content"] == "二" * 200
        # 全部三轮问答仍完整保存在数据库里，裁剪只影响发给模型的内容
        assert len(client.get(f"/api/conversations/{cid}/messages").json()) == 6


def test_history_can_be_disabled(tmp_path, sample_repo):
    llm = ScriptedLLM([])
    with make_client(tmp_path, llm, history_max_chars=0) as client:
        pid = client.post("/api/projects", json={"root_path": str(sample_repo)}).json()["id"]
        cid = client.post(f"/api/projects/{pid}/conversations", json={}).json()["id"]
        llm.replies.extend([reply("一"), reply("二")])
        client.post(f"/api/conversations/{cid}/messages", json={"content": "order"})
        client.post(f"/api/conversations/{cid}/messages", json={"content": "login"})
        assert [m["role"] for m in llm.calls[1]] == ["system", "user"]


# ---------- 失败场景 ----------


def test_asking_without_llm_configuration_is_rejected_and_saves_nothing(tmp_path, sample_repo):
    settings = Settings(repopilot_data_dir=tmp_path / "data", _env_file=None)
    with TestClient(create_app(settings)) as client:
        pid = client.post("/api/projects", json={"root_path": str(sample_repo)}).json()["id"]
        cid = client.post(f"/api/projects/{pid}/conversations", json={}).json()["id"]
        response = client.post(f"/api/conversations/{cid}/messages", json={"content": "login"})
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "llm_not_configured"
    assert set(error["details"]["missing"]) == {"LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"}
    assert client.get(f"/api/conversations/{cid}/messages").json() == []


class FailingLLM:
    def chat(self, messages, **_kwargs) -> ChatResult:
        raise LLMRateLimitError("限流", details={"status_code": 429})


def test_model_failure_is_reported_and_saves_nothing(tmp_path, sample_repo):
    with make_client(tmp_path, FailingLLM()) as client:
        pid = client.post("/api/projects", json={"root_path": str(sample_repo)}).json()["id"]
        cid = client.post(f"/api/projects/{pid}/conversations", json={}).json()["id"]
        response = client.post(f"/api/conversations/{cid}/messages", json={"content": "login"})
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "llm_rate_limited"
        # 失败的提问不留半截记录
        assert client.get(f"/api/conversations/{cid}/messages").json() == []
        assert client.get(f"/api/projects/{pid}/conversations").json()[0]["message_count"] == 0


def test_asking_in_missing_conversation_returns_404(chat):
    response = chat.client.post("/api/conversations/9999/messages", json={"content": "login"})
    assert response.status_code == 404


@pytest.mark.parametrize("content", ["", " ", "x" * 4001])
def test_invalid_question_is_rejected(chat, content):
    cid = new_conversation(chat)
    response = chat.client.post(f"/api/conversations/{cid}/messages", json={"content": content})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_argument"


# ---------- 会话管理 ----------


def test_conversation_lifecycle(chat):
    first = new_conversation(chat)
    titled = new_conversation(chat, title="关于登录")
    listing = chat.client.get(f"/api/projects/{chat.project_id}/conversations").json()
    assert [(c["id"], c["title"], c["message_count"]) for c in listing] == [
        (titled, "关于登录", 0),
        (first, "新会话", 0),
    ]
    chat.llm.replies.append(reply("见 [C1]。"))
    ask(chat, first, "login")
    listing = chat.client.get(f"/api/projects/{chat.project_id}/conversations").json()
    # 有新消息的会话排在前面，并带上消息数
    assert [(c["id"], c["message_count"]) for c in listing] == [(first, 2), (titled, 0)]

    assert chat.client.delete(f"/api/conversations/{first}").status_code == 204
    assert chat.client.get(f"/api/conversations/{first}").status_code == 404
    assert chat.client.get(f"/api/conversations/{first}/messages").status_code == 404
    assert [
        c["id"] for c in chat.client.get(f"/api/projects/{chat.project_id}/conversations").json()
    ] == [titled]


def test_conversation_for_missing_project_returns_404(chat):
    response = chat.client.post("/api/projects/9999/conversations", json={})
    assert response.status_code == 404


def test_deleting_project_removes_conversations(chat):
    cid = new_conversation(chat)
    chat.llm.replies.append(reply("见 [C1]。"))
    ask(chat, cid, "login")
    assert chat.client.delete(f"/api/projects/{chat.project_id}").status_code == 204
    assert chat.client.get(f"/api/conversations/{cid}").status_code == 404
