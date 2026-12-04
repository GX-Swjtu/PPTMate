import json
from unittest.mock import Mock

import httpx
import pytest
from openai import APIStatusError, OpenAI
from services.mem0_embedding import ChunkingMemoryEmbedder
from services.mem0_oss_memory import memory_from_config


def gateway_error(status, message):
    response = httpx.Response(status, request=httpx.Request("POST", "http://gateway/embeddings"))
    return APIStatusError(message, response=response, body=None)


def limited_embed(text, memory_action):
    if len(text) > 3000:
        raise gateway_error(400, "Bad gateway: upstream returned 400")
    return [0, 7] if text.startswith("乙") else [2, 0]


@pytest.fixture
def upstream():
    provider = Mock()
    provider.config.embedding_dims = 2
    provider.embed.side_effect = limited_embed
    return provider


def test_accepted_long_input_retains_native_vector_and_one_call(upstream):
    text = "a" * 15000
    upstream.embed.side_effect = None
    upstream.embed.return_value = [2, 3]
    assert ChunkingMemoryEmbedder(upstream).embed(text, "search") == [2, 3]
    upstream.embed.assert_called_once_with(text, "search")


def test_full_text_and_weighted_unit_vectors_match_migration(upstream):
    text = "甲" * 12000 + "乙" * 3000 + "乙" * 7
    vector = ChunkingMemoryEmbedder(upstream).embed(text, "update")
    calls = [call.args for call in upstream.embed.call_args_list]
    assert calls[0] == (text, "update")
    assert "".join(chunk for chunk, _ in calls[1:]) == text
    assert all(action == "update" for _, action in calls)
    norm = (12000**2 + 3007**2) ** 0.5
    assert vector == pytest.approx([12000 / norm, 3007 / norm])


def test_batch_keeps_native_path_and_falls_back_per_input_in_order(upstream):
    adapter = ChunkingMemoryEmbedder(upstream)
    upstream.embed_batch.return_value = [[0, 7], [2, 0]]
    assert adapter.embed_batch(["乙", "甲"]) == [[0, 7], [2, 0]]
    upstream.embed.assert_not_called()
    upstream.embed_batch.side_effect = gateway_error(413, "request too large")
    assert adapter.embed_batch(["乙", "甲" * 5000, "甲"]) == [[0, 7], [1, 0], [2, 0]]


@pytest.mark.parametrize(
    "status,message",
    [
        (401, "unauthorized"),
        (429, "rate limit"),
        (500, "upstream returned 400"),
        (400, "unsupported dimensions"),
    ],
)
def test_unrelated_failures_are_propagated_without_retries(upstream, status, message):
    upstream.embed.side_effect = gateway_error(status, message)
    with pytest.raises(APIStatusError):
        ChunkingMemoryEmbedder(upstream).embed("甲" * 15000)
    assert upstream.embed.call_count == 1


@pytest.mark.parametrize("bad_vector", [[0, 0], [float("nan"), 1], [0, 1, 2]])
def test_bad_chunk_vector_fails_the_whole_embedding(upstream, bad_vector):
    upstream.embed.side_effect = [gateway_error(400, "maximum context length"), [0, 1], bad_vector]
    with pytest.raises(ValueError, match="Invalid Mem0 embedding"):
        ChunkingMemoryEmbedder(upstream).embed("甲" * 4000)


def test_mem0_stores_one_scoped_memory_and_can_retrieve_it(tmp_path, monkeypatch):
    monkeypatch.setenv("MEM0_DIR", str(tmp_path))
    monkeypatch.setenv("MEM0_TELEMETRY", "False")
    import mem0.memory.main as mem0_main

    def gateway(request):
        payload = json.loads(request.content)
        assert payload["model"] == "pptmate-embedding"
        assert payload["dimensions"] == 2
        (text,) = payload["input"]
        if len(text) > 3000:
            return httpx.Response(
                400, json={"error": {"message": "Bad gateway: upstream returned 400"}}
            )
        if text.startswith("丙"):
            return httpx.Response(503, json={"error": {"message": "unavailable"}})
        return httpx.Response(
            200, json={"data": [{"index": 0, "embedding": limited_embed(text, "add")}]}
        )

    sdk = OpenAI(
        api_key="test",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(gateway)),
    )
    monkeypatch.setattr("mem0.embeddings.openai.OpenAI", lambda **kwargs: sdk)
    monkeypatch.setattr("mem0.llms.openai.OpenAI", lambda **kwargs: sdk)
    monkeypatch.setattr(mem0_main, "mem0_dir", str(tmp_path))
    monkeypatch.setattr(mem0_main, "lemmatize_for_bm25", lambda text: text)
    monkeypatch.setattr(mem0_main, "extract_entities", lambda text: [])
    monkeypatch.setattr("mem0.vector_stores.qdrant.Qdrant._get_bm25_encoder", lambda self: None)
    memory = memory_from_config(
        {
            "llm": {"provider": "openai", "config": {"model": "unused"}},
            "embedder": {
                "provider": "openai",
                "config": {"model": "pptmate-embedding", "embedding_dims": 2},
            },
            "vector_store": {
                "provider": "qdrant",
                "config": {
                    "path": str(tmp_path / "qdrant"),
                    "collection_name": "memories",
                    "embedding_model_dims": 2,
                },
            },
            "history_db_path": str(tmp_path / "history.db"),
        },
        telemetry_base=str(tmp_path / "telemetry"),
    )
    text = "甲" * 15000 + "乙" * 7
    try:
        added = memory.add(text, user_id="deck-A", infer=False)["results"]
        assert len(added) == 1
        results = memory.search(text, filters={"user_id": "deck-A"})["results"]
        assert [(r["id"], r["user_id"], r["memory"]) for r in results] == [
            (added[0]["id"], "deck-A", text)
        ]
        with pytest.raises(APIStatusError) as exc:
            memory.add("甲" * 3000 + "丙", user_id="deck-B", infer=False)
        assert exc.value.status_code == 503
        assert memory.search(text, filters={"user_id": "deck-B"})["results"] == []
    finally:
        memory.vector_store.client.close()
        memory.db.close()
        sdk.close()
