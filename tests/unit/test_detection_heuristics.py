"""Direct unit tests for clasp.api.detection and malformed-input guards in clasp.api.detect."""

from __future__ import annotations

from clasp.api.detect import RequestType, detect
from clasp.api.detection import (
    is_filepath_extraction_request,
    is_prefix_detection_request,
    is_quota_check_request,
    is_suggestion_mode_request,
    is_title_generation_request,
)


def test_detect_handles_non_int_max_tokens_and_none_messages():
    for bad_max_tokens in (None, True, False, "5"):
        body = {
            "model": "m",
            "max_tokens": bad_max_tokens,
            "messages": [{"role": "user", "content": "hello"}],
        }
        assert detect(body) == RequestType.INTERACTIVE

    assert detect({"model": "m", "max_tokens": 100, "messages": None}) == RequestType.INTERACTIVE


def test_quota_check_requires_word_boundary_no_tools_and_real_int():
    assert is_quota_check_request(
        {"max_tokens": 1, "messages": [{"role": "user", "content": "check quota"}]}
    )
    assert not is_quota_check_request(
        {"max_tokens": 1, "messages": [{"role": "user", "content": "quotable text"}]}
    )
    assert not is_quota_check_request(
        {"max_tokens": True, "messages": [{"role": "user", "content": "quota"}]}
    )
    assert not is_quota_check_request(
        {
            "max_tokens": 1,
            "tools": [{"name": "bash"}],
            "messages": [{"role": "user", "content": "quota"}],
        }
    )
    assert not is_quota_check_request({"max_tokens": 1, "messages": None})


def test_title_generation_requires_single_user_message():
    sys_prompt = "Generate a concise sentence-case title for this session."
    assert is_title_generation_request(
        {"system": sys_prompt, "messages": [{"role": "user", "content": "refactor auth"}]}
    )
    # Multi-turn conversations must NOT be misclassified as title generation.
    assert not is_title_generation_request(
        {
            "system": sys_prompt,
            "messages": [
                {"role": "user", "content": "turn 1"},
                {"role": "assistant", "content": "reply"},
                {"role": "user", "content": "turn 2"},
            ],
        }
    )
    # Missing messages / None messages must return False safely.
    assert not is_title_generation_request({"system": sys_prompt, "messages": None})
    assert not is_title_generation_request({"system": sys_prompt, "messages": []})


def test_suggestion_mode_checks_latest_user_message_only_and_skips_tools():
    assert is_suggestion_mode_request(
        {"messages": [{"role": "user", "content": "[SUGGESTION MODE: next prompt]"}]}
    )
    # Historical quote must not trigger on a later turn.
    assert not is_suggestion_mode_request(
        {
            "messages": [
                {"role": "user", "content": "[SUGGESTION MODE: old turn]"},
                {"role": "assistant", "content": "done"},
                {"role": "user", "content": "now write tests for auth.py"},
            ]
        }
    )
    # Requests carrying tools must not be treated as suggestion-mode probes.
    assert not is_suggestion_mode_request(
        {
            "tools": [{"name": "edit"}],
            "messages": [{"role": "user", "content": "[SUGGESTION MODE: x]"}],
        }
    )
    assert not is_suggestion_mode_request({"messages": None})


def test_prefix_and_filepath_detectors_handle_none_messages_and_parse():
    assert is_prefix_detection_request({"messages": None}) == (False, "")
    assert is_filepath_extraction_request({"messages": None}) == (False, "", "")

    matched, cmd = is_prefix_detection_request(
        {
            "messages": [
                {
                    "role": "user",
                    "content": "<policy_spec>...</policy_spec>\nCommand: git status",
                }
            ]
        }
    )
    assert (matched, cmd) == (True, "git status")

    fp_ok, fp_cmd, fp_out = is_filepath_extraction_request(
        {
            "system": "Extract any file paths from the command output.",
            "messages": [
                {
                    "role": "user",
                    "content": "Command: ls\nOutput: src/app.py\n\n<extra>ignored</extra>",
                }
            ],
        }
    )
    assert (fp_ok, fp_cmd, fp_out) == (True, "ls", "src/app.py")
