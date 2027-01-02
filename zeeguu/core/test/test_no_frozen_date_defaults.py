"""
A default like `before_date=datetime.now()` is computed once, when the module
loads, so every later call gets the time the server started. Such a default
should be None, with the current time filled in inside the function.
"""
import ast
from datetime import datetime
from pathlib import Path

import zeeguu
from zeeguu.core.model.video import Video

CURRENT_TIME_CALLS = {"now", "utcnow", "today", "time"}


def _reads_the_clock(node):
    return any(
        isinstance(n, ast.Call)
        and isinstance(n.func, (ast.Attribute, ast.Name))
        and (n.func.attr if isinstance(n.func, ast.Attribute) else n.func.id)
        in CURRENT_TIME_CALLS
        for n in ast.walk(node)
    )


def frozen_date_defaults(source):
    """[(line, function name)] of the defaults that read the clock."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            defaults = node.args.defaults + [d for d in node.args.kw_defaults if d]
            name = getattr(node, "name", "lambda")
            found += [(d.lineno, name) for d in defaults if _reads_the_clock(d)]
    return found


def test_finds_a_frozen_default():
    assert frozen_date_defaults("def f(a, t=datetime.now()): pass") == [(1, "f")]
    assert frozen_date_defaults("def f(*, t=date.today() + day): pass") == [(1, "f")]
    assert frozen_date_defaults("def f(t=None, d=datetime(1970, 1, 1)): pass") == []


def test_no_default_argument_reads_the_clock():
    root = Path(zeeguu.__file__).parent
    frozen = [
        f"{path.relative_to(root)}:{line} {name}"
        for path in sorted(root.rglob("*.py"))
        for line, name in frozen_date_defaults(path.read_text(encoding="utf-8"))
    ]
    assert frozen == []


def test_video_is_crawled_when_it_is_created():
    before = datetime.now()
    video = Video(
        video_unique_key="key",
        title="title",
        source=None,
        description="",
        published_time=None,
        channel=None,
        thumbnail_url=None,
        duration=0,
        language=None,
    )
    assert before <= video.crawled_at <= datetime.now()
