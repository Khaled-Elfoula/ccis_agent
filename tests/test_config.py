"""Tests for reading the model settings from the environment."""

import logging

import config


def test_the_main_gemini_model_is_the_first_of_the_default_chain():
    assert config.MAIN_MODEL == "gemini-3.1-flash-lite"
    assert config.DEFAULT_CHAIN[0] == ("gemini", config.MAIN_MODEL)


def test_a_lowercase_api_id_is_a_model_id():
    assert config.is_model_id("gemini-3.1-flash-lite")
    assert config.is_model_id("gemini-2.5-pro")
    assert config.is_model_id("gemma-3-27b-it")


def test_a_display_name_is_not_a_model_id():
    assert not config.is_model_id("Gemini 4 Hydrogen")
    assert not config.is_model_id("Gemini-3.1-Flash")
    assert not config.is_model_id("gemini 3.1 flash")
    assert not config.is_model_id("")




def test_the_default_chain_is_the_gemini_models_then_the_gateway():
    assert config.DEFAULT_CHAIN == (
        ("gemini", "gemini-3.1-flash-lite"),
        ("gemini", "gemini-4-hydrogen"),
        ("gemini", "gemini-3.6-flash"),
        ("gemini", "gemini-3.5-flash-lite"),
        ("openai", "DeepSeek-V4.1-Flash"),
    )


def test_a_chain_entry_is_a_provider_and_a_model():
    assert config.parse_chain("gemini:a, openai:B , gemini:c") == [
        ("gemini", "a"),
        ("openai", "B"),
        ("gemini", "c"),
    ]


def test_a_chain_entry_without_a_provider_or_model_is_dropped(caplog):
    with caplog.at_level(logging.WARNING):
        assert config.parse_chain("a, gemini:, :b") == []
    assert "expected provider:model" in caplog.text


def test_an_unknown_provider_in_the_chain_is_dropped(caplog):
    with caplog.at_level(logging.WARNING):
        assert config.parse_chain("nope:x, gemini:a") == [("gemini", "a")]
    assert "unknown provider" in caplog.text


def test_a_gemini_display_name_is_dropped_from_the_chain(caplog):
    with caplog.at_level(logging.WARNING):
        assert config.parse_chain("gemini:Gemini 4 Hydrogen,gemini:gemini-3.1-flash-lite") == [
            ("gemini", "gemini-3.1-flash-lite")
        ]
    assert "Gemini 4 Hydrogen" in caplog.text
    assert "not a lowercase API model ID" in caplog.text


def test_a_gateway_model_id_with_capitals_is_kept():
    assert config.parse_chain("openai:DeepSeek-V4.1-Flash") == [
        ("openai", "DeepSeek-V4.1-Flash")
    ]


def test_a_chain_entry_without_a_key_is_dropped(monkeypatch, caplog):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "key")
    monkeypatch.setattr(config, "PRIMARY_PROVIDER_API_KEY", "")
    with caplog.at_level(logging.WARNING):
        kept = config.chain("gemini:a,openai:B")
    assert kept == [("gemini", "a")]
    assert "no key for openai" in caplog.text


def test_an_empty_chain_uses_the_default_order(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "key")
    monkeypatch.setattr(config, "PRIMARY_PROVIDER_API_KEY", "key")
    assert config.chain("") == list(config.DEFAULT_CHAIN)


def test_the_chain_keeps_the_given_order(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "key")
    monkeypatch.setattr(config, "PRIMARY_PROVIDER_API_KEY", "key")
    assert config.chain("openai:DeepSeek-V4.1-Flash,gemini:gemini-4-hydrogen") == [
        ("openai", "DeepSeek-V4.1-Flash"),
        ("gemini", "gemini-4-hydrogen"),
    ]


def test_the_model_main_py_checks_is_the_first_of_the_chain():
    assert config.CHAIN
    assert config.MODEL == config.CHAIN[0][1]
    assert config.MODEL
