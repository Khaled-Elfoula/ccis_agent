"""Tests for reading the model settings from the environment."""

import logging

import config


def test_models_reads_a_comma_separated_list(monkeypatch):
    monkeypatch.setenv("TEST_MODELS", " a , b ,, a ")
    assert config._models("TEST_MODELS") == ["a", "b"]


def test_models_uses_the_default_when_the_setting_is_unset(monkeypatch):
    monkeypatch.delenv("TEST_MODELS", raising=False)
    assert config._models("TEST_MODELS", ("x", "y")) == ["x", "y"]


def test_the_chain_prefers_the_new_setting(monkeypatch):
    monkeypatch.delenv("MODELS", raising=False)
    monkeypatch.setenv("MODEL_FALLBACKS", "gemini-a, gemini-b")
    monkeypatch.setenv("MODEL_FALLBACK", "old-model")
    assert config._model_chain() == ["gemini-a", "gemini-b"]


def test_the_chain_still_reads_the_older_single_setting(monkeypatch):
    monkeypatch.delenv("MODELS", raising=False)
    monkeypatch.delenv("MODEL_FALLBACKS", raising=False)
    monkeypatch.setenv("MODEL_FALLBACK", "old-model")
    assert config._model_chain() == ["old-model"]


def test_the_chain_defaults_to_the_four_models_in_order(monkeypatch):
    monkeypatch.delenv("MODELS", raising=False)
    monkeypatch.delenv("MODEL_FALLBACKS", raising=False)
    monkeypatch.delenv("MODEL_FALLBACK", raising=False)
    assert config._model_chain() == [
        "gemini-3.1-flash-lite",
        "gemini-4-hydrogen",
        "gemini-3.6-flash",
        "gemini-3.5-flash-lite",
    ]


def test_the_main_gemini_model_is_the_first_one():
    assert config.MAIN_MODEL == "gemini-3.1-flash-lite"
    assert config.MODEL == "gemini-3.1-flash-lite"
    assert config.MODEL_FALLBACKS == config.MODELS


def test_a_lowercase_api_id_is_a_model_id():
    assert config.is_model_id("gemini-3.1-flash-lite")
    assert config.is_model_id("gemini-2.5-pro")
    assert config.is_model_id("gemma-3-27b-it")


def test_a_display_name_is_not_a_model_id():
    assert not config.is_model_id("Gemini 4 Hydrogen")
    assert not config.is_model_id("Gemini-3.1-Flash")
    assert not config.is_model_id("gemini 3.1 flash")
    assert not config.is_model_id("")


def test_an_entry_that_is_not_a_model_id_is_dropped_with_a_warning(monkeypatch, caplog):
    monkeypatch.setenv("MODELS", "Gemini 4 Hydrogen, gemini-3.1-flash-lite")
    with caplog.at_level(logging.WARNING):
        chain = config._model_chain()
    assert chain == ["gemini-3.1-flash-lite"]
    assert "Gemini 4 Hydrogen" in caplog.text
    assert "not a lowercase API model ID" in caplog.text
