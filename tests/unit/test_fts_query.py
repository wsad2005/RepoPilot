"""FTS5 查询构建：重点验证用户输入无法改变查询逻辑，也不会造成语法错误。"""

import pytest

from repopilot.retrieval.fts import build_keyword_query, tokenize_query


def test_single_identifier_matches_exact_and_prefix():
    assert build_keyword_query("login").match == '("login" OR "login"*)'


def test_stop_words_are_dropped_and_case_folded():
    assert tokenize_query("Where is the Login function?") == ["login", "function"]


def test_snake_case_identifier_stays_one_phrase():
    assert build_keyword_query("hash_password").match == '("hash_password" OR "hash_password"*)'


def test_tokens_are_joined_with_or():
    match = build_keyword_query("upload file").match
    assert match == '("upload" OR "upload"*) OR ("file" OR "file"*)'


def test_repeated_tokens_are_deduplicated():
    assert build_keyword_query("login LOGIN login").tokens == ("login",)


def test_cjk_runs_are_kept_as_one_token():
    # 默认分词器不切分中文，所以整段中文是一个词，只能命中完全相同的文字
    assert tokenize_query("文件上传 在哪里") == ["文件上传", "在哪里"]


@pytest.mark.parametrize(
    "query",
    [
        "",
        "   ",
        "???",
        "*",
        "()",
        "!!!!",
    ],
)
def test_input_without_valid_tokens_yields_empty_query(query):
    kw = build_keyword_query(query)
    assert kw.is_empty


@pytest.mark.parametrize(
    ("query", "expected_tokens"),
    [
        ('" OR 1=1; --', ("1",)),  # 操作符、引号与注释符被丢弃，只剩普通词
        ("NEAR(a b)", ("near", "b")),
        ("a NOT b", ("b",)),  # NOT 是停用词
        ("col:val AND x", ("col", "val", "x")),
        ("(login))", ("login",)),
        ("^login", ("login",)),
        ('login"', ("login",)),
    ],
)
def test_special_syntax_is_neutralised(query, expected_tokens):
    # FTS5 语法符号全部被丢弃，剩下的词只会作为普通短语或前缀匹配
    assert build_keyword_query(query).tokens == expected_tokens
    match = build_keyword_query(query).match
    for token in expected_tokens:
        assert f'("{token}" OR "{token}"*)' in match
    assert match.count('"') == 4 * len(expected_tokens)
