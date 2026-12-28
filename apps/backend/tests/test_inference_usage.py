"""inference usage 归一：缓存命中必须计入总输入口径。"""

from src.inference import usage


def test_openai_usage_keeps_prompt_total_and_cache_bucket():
    canon, source = usage.normalize_usage(
        {
            "prompt_tokens": 10,
            "completion_tokens": 2,
            "prompt_tokens_details": {"cached_tokens": 4},
        }
    )
    assert source == "reported"
    assert canon["input_tokens"] == 10
    assert canon["output_tokens"] == 2
    assert canon["cache_read_tokens"] == 4


def test_anthropic_usage_adds_cache_to_total_input():
    canon, source = usage.normalize_usage(
        {
            "input_tokens": 9,
            "output_tokens": 1,
            "cache_read_input_tokens": 3,
            "cache_creation_input_tokens": 2,
        }
    )
    assert source == "reported"
    assert canon["input_tokens"] == 14
    assert canon["cache_read_tokens"] == 3
    assert canon["cache_write_tokens"] == 2
    assert canon["output_tokens"] == 1


def test_anthropic_usage_cache_only_still_counts_input():
    canon, source = usage.normalize_usage(
        {"output_tokens": 1, "cache_read_input_tokens": 50}
    )
    assert source == "reported"
    assert canon["input_tokens"] == 50
    assert canon["cache_read_tokens"] == 50


def test_canonical_usage_does_not_double_count_cache():
    canon, source = usage.normalize_usage(
        {
            "input_tokens": 100,
            "output_tokens": 7,
            "cache_read_tokens": 80,
            "cache_write_tokens": 5,
        }
    )
    assert source == "reported"
    assert canon["input_tokens"] == 100
    assert canon["cache_read_tokens"] == 80
    assert canon["cache_write_tokens"] == 5
