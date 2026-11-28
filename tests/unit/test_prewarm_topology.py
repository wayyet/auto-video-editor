from __future__ import annotations

import pytest

import config
import graph as graph_module


def _build(monkeypatch: pytest.MonkeyPatch, *, qc: bool, ai: bool):
    monkeypatch.setattr(config, "ASSEMBLY_QC_GATE_ENABLED", qc)
    monkeypatch.setattr(config, "STORYLINE_ENABLE_AI_TRANSITION", ai)
    monkeypatch.setattr(
        "storyline_capabilities.ai_transition_client.ENABLE_AI_TRANSITION", ai
    )
    return graph_module._build_state_graph()


@pytest.mark.parametrize("qc", [True, False])
@pytest.mark.parametrize("ai", [True, False])
def test_17a_wiring_and_barrier(
    monkeypatch: pytest.MonkeyPatch, *, qc: bool, ai: bool
) -> None:
    g = _build(monkeypatch, qc=qc, ai=ai)
    edges = set(g.edges)
    barriers = {(frozenset(srcs), dst) for srcs, dst in g.waiting_edges}

    assert "node_17a_synthesize_english_tts" in g.nodes
    assert (
        "node_16a_translate_and_check",
        "node_17a_synthesize_english_tts",
    ) in edges
    assert (
        "node_10b_inject_text_fx_en",
        "node_17_inject_english_tts",
    ) not in edges
    assert (
        frozenset(
            {
                "node_10b_inject_text_fx_en",
                "node_17a_synthesize_english_tts",
            }
        ),
        "node_17_inject_english_tts",
    ) in barriers
    assert (
        frozenset(
            {"node_15_localize_covers_en", "node_17_inject_english_tts"}
        ),
        "node_09_inject_fx",
    ) in barriers


@pytest.mark.parametrize("qc", [True, False])
@pytest.mark.parametrize("ai", [True, False])
def test_prep_nodes_stay_outside_qa_retry_loop(
    monkeypatch: pytest.MonkeyPatch, *, qc: bool, ai: bool
) -> None:
    g = _build(monkeypatch, qc=qc, ai=ai)
    retry_nodes = {"storyline_group_clips"}
    grew = True
    while grew:
        grew = False
        for src, dst in g.edges:
            if src in retry_nodes and dst not in retry_nodes:
                retry_nodes.add(dst)
                grew = True
        for srcs, dst in g.waiting_edges:
            if dst not in retry_nodes and all(src in retry_nodes for src in srcs):
                retry_nodes.add(dst)
                grew = True

    prep_nodes = {
        "node_17a_synthesize_english_tts",
        "prewarm_subtitle_scout",
    }
    assert not (prep_nodes & retry_nodes)


@pytest.mark.parametrize("qc", [True, False])
@pytest.mark.parametrize("ai", [True, False])
def test_scout_wiring_and_barrier(
    monkeypatch: pytest.MonkeyPatch, *, qc: bool, ai: bool
) -> None:
    g = _build(monkeypatch, qc=qc, ai=ai)
    edges = set(g.edges)
    barriers = {(frozenset(srcs), dst) for srcs, dst in g.waiting_edges}

    assert "prewarm_subtitle_scout" in g.nodes
    assert ("storyline_split_shots", "prewarm_subtitle_scout") in edges
    assert ("storyline_filter_clips", "storyline_group_clips") not in edges
    assert (
        frozenset({"storyline_filter_clips", "prewarm_subtitle_scout"}),
        "storyline_group_clips",
    ) in barriers
    assert "prewarm_subtitle_scout" not in g.branches
