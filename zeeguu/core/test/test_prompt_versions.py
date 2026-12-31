"""
A prompt whose text changes must get a new version name: stored LLM outputs are
stamped with the version. See tools/check_prompt_versions.py.
"""

from tools.check_prompt_versions import compare, current, load_lock


def test_no_prompt_changed_without_a_new_version():
    changed, _ = compare(current(), load_lock())
    assert not changed, (
        f"Prompt text changed but its version did not: {changed}. "
        "Save the change as a new version and point the code at it."
    )


def test_every_prompt_version_is_recorded():
    _, new = compare(current(), load_lock())
    assert not new, (
        f"Unrecorded prompt versions: {new}. "
        "Run: python -m tools.check_prompt_versions --update"
    )


def test_an_edit_in_place_is_detected():
    assert compare({"p-v1": "new"}, {"p-v1": "old"}) == (["p-v1"], [])
