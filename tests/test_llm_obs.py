from Mojing.infra.llm_obs import drain_turn, observe_generation, open_turn, render_prometheus


def test_generation_is_counted_and_drained_for_the_current_turn():
    open_turn()
    observe_generation(
        ttft_seconds=1.2,
        input_tokens=100,
        output_tokens=20,
        cached_tokens=80,
        model="test-model",
    )
    text = render_prometheus()
    assert "mojing_llm_calls_total " in text
    assert "mojing_llm_input_tokens_total " in text
    assert 'mojing_llm_ttft_seconds_bucket{le="2"}' in text
    pending = drain_turn()
    assert pending[0]["model"] == "test-model"
    assert pending[0]["cached_tokens"] == 80
    assert pending[0]["ttft_ms"] == 1200.0
    assert drain_turn() == []
